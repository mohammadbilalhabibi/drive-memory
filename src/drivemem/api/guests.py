"""Temporary guest drivers for the public demo.

A visitor starts either with an example driver, a copy of a simulated development driver (its
events and the memories learned from them), or as a new driver with no memories. Each guest
has a new driver id, so visitors never see each other's chats. A guest ends after
`guest_hours`; then everything of that driver is erased.
"""

import asyncio
import json
import secrets
import uuid
from datetime import date, datetime, time, timedelta
from pathlib import Path

from pydantic import BaseModel
from sqlalchemy import DateTime, String, delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import Mapped, mapped_column

from drivemem.api.accounts import ERASED_GUESTS, ApiBase, UsageRow
from drivemem.config import Settings
from drivemem.memory.store import MemoryRecord, MemoryStore
from drivemem.schema import Event, EventKind

TEMPLATES = Path(__file__).parent / "demo_drivers.json"
PREFIX = "guest-"


class TemplateMemory(BaseModel):
    """One memory version of a template driver."""

    lineage_id: str
    topic: str
    value: str
    statement: str
    source: EventKind
    valid_from: datetime
    valid_to: datetime | None
    evidence: list[str]


class Template(BaseModel):
    """A simulated development driver to copy for guests."""

    driver: str
    events: list[Event]
    memories: list[TemplateMemory]


def load_templates(path: Path = TEMPLATES) -> list[Template]:
    """The packaged templates (made by scripts/export_demo_drivers.py)."""
    data = json.loads(path.read_text("utf-8"))
    return [Template.model_validate(d) for d in data["drivers"]]


def copy_template(template: Template, driver_id: str) -> tuple[list[Event], list[MemoryRecord]]:
    """The template's events and memories under a new driver id, with new event and lineage
    ids, so copies never share a row or an id."""
    prefix = template.driver + "-"

    def event_id(old: str) -> str:
        return f"{driver_id}-{old.removeprefix(prefix)}"

    events = [e.model_copy(update={"event_id": event_id(e.event_id), "driver_id": driver_id})
              for e in template.events]
    lineages: dict[str, str] = {}
    records = [MemoryRecord(id=0, driver_id=driver_id,
                            lineage_id=lineages.setdefault(m.lineage_id, str(uuid.uuid4())),
                            topic=m.topic, value=m.value, statement=m.statement, source=m.source,
                            valid_from=m.valid_from, valid_to=m.valid_to,
                            evidence=[event_id(x) for x in m.evidence])
               for m in template.memories]
    return events, records


class GuestRow(ApiBase):
    """A guest driver and when it ends."""

    __tablename__ = "guests"

    driver_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime, index=True)


class GuestLimitReached(Exception):
    """No new guest now; the message says why."""


class Guests:
    """Create guest drivers and erase them when they end."""

    def __init__(self, store: MemoryStore, settings: Settings,
                 templates: list[Template] | None = None) -> None:
        self.store = store
        self.settings = settings
        self.templates = templates if templates is not None else load_templates()
        self._sessions = async_sessionmaker(store.engine, expire_on_commit=False)
        self._per_ip: dict[tuple[str, str], int] = {}  # (day, ip) -> guests; memory only
        self._lock = asyncio.Lock()

    async def create_tables(self) -> None:
        """Create the guests table if it does not exist."""
        async with self.store.engine.begin() as conn:
            await conn.run_sync(ApiBase.metadata.create_all)

    async def create(self, client_ip: str, now: datetime,
                     example: bool = True) -> tuple[str, datetime]:
        """A new guest driver: (driver id, end time). With `example` it starts as a copy of a
        template, otherwise with no memories. Raises GuestLimitReached when the daily limits
        are used up."""
        async with self._lock:
            day = now.date().isoformat()
            self._per_ip = {k: v for k, v in self._per_ip.items() if k[0] == day}
            if self._per_ip.get((day, client_ip), 0) >= self.settings.guest_per_ip_daily:
                raise GuestLimitReached("too many demo sessions from your network today, "
                                        "please try again tomorrow")
            if await self.started_today(now) >= self.settings.guest_daily_limit:
                raise GuestLimitReached("the demo is full for today, please try again tomorrow")
            driver_id = PREFIX + secrets.token_hex(6)
            expires = now + timedelta(hours=self.settings.guest_hours)
            async with self._sessions.begin() as session:
                session.add(GuestRow(driver_id=driver_id, created_at=now, expires_at=expires))
            if example:
                events, records = copy_template(secrets.choice(self.templates), driver_id)
                memory = self.store.driver(driver_id)
                await memory.add_events(events)
                await memory.import_records(records)
            self._per_ip[(day, client_ip)] = self._per_ip.get((day, client_ip), 0) + 1
            return driver_id, expires

    async def started_today(self, now: datetime) -> int:
        """Guests started since midnight (UTC)."""
        async with self._sessions() as session:
            return await session.scalar(select(func.count()).select_from(GuestRow).where(
                GuestRow.created_at >= datetime.combine(now.date(), time()))) or 0

    async def expires_at(self, driver_id: str) -> datetime | None:
        """When a guest ends; None for a driver with an account."""
        async with self._sessions() as session:
            return await session.scalar(
                select(GuestRow.expires_at).where(GuestRow.driver_id == driver_id))

    async def remove_expired(self, now: datetime) -> list[str]:
        """Erase every guest whose time is over (memories, events, message counts). Today's
        message count moves to the row of erased guests, so the daily total stays right."""
        async with self._sessions() as session:
            ended = list(await session.scalars(
                select(GuestRow.driver_id).where(GuestRow.expires_at <= now)))
        for driver_id in ended:
            await self.store.driver(driver_id).erase(at=now, requested_by="guest session ended")
            async with self._sessions.begin() as session:
                await _keep_todays_count(session, driver_id, now.date())
                await session.execute(delete(UsageRow).where(UsageRow.driver_id == driver_id))
                await session.execute(delete(GuestRow).where(GuestRow.driver_id == driver_id))
        return ended


async def _keep_todays_count(session: AsyncSession, driver_id: str, today: date) -> None:
    """Add a guest's messages of today to the erased guests' row; earlier days count for no
    limit, so their rows go."""
    sent = await session.scalar(select(UsageRow.messages).where(
        UsageRow.driver_id == driver_id, UsageRow.day == today))
    if sent:
        row = await session.get(UsageRow, (ERASED_GUESTS, today), with_for_update=True)
        if row is None:
            session.add(UsageRow(driver_id=ERASED_GUESTS, day=today, messages=sent))
        else:
            row.messages += sent
    await session.execute(delete(UsageRow).where(UsageRow.driver_id == ERASED_GUESTS,
                                                 UsageRow.day < today))
