"""Versioned memories per driver.

Driver separation is enforced here, not in a prompt: code gets a `DriverMemory` for one driver,
and every query it runs filters on that driver. There is no method that reads across drivers.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict
from sqlalchemy import JSON, DateTime, Integer, Select, String, Text, delete, event, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from drivemem.schema import EventKind


class Base(DeclarativeBase):
    """Base class of the tables."""


class MemoryRow(Base):
    """One version of a memory. Versions of the same memory share a lineage_id."""

    __tablename__ = "memories"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    driver_id: Mapped[str] = mapped_column(String(64), index=True)
    lineage_id: Mapped[str] = mapped_column(String(36), index=True)
    topic: Mapped[str] = mapped_column(String(200))
    value: Mapped[str] = mapped_column(String(500))
    statement: Mapped[str] = mapped_column(Text)
    source: Mapped[str] = mapped_column(String(16))
    valid_from: Mapped[datetime] = mapped_column(DateTime)
    valid_to: Mapped[datetime | None] = mapped_column(DateTime, default=None)
    evidence: Mapped[list[str]] = mapped_column(JSON, default=list)


class DeletionRow(Base):
    """Proof that a deletion happened. It keeps none of the deleted content.

    `blocked_topic` is set only for learned habits and routines, so the detectors do not learn
    them again from the car's signals after the driver asked to forget them.
    """

    __tablename__ = "deletions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    driver_id: Mapped[str] = mapped_column(String(64), index=True)
    deleted_at: Mapped[datetime] = mapped_column(DateTime)
    requested_by: Mapped[str] = mapped_column(String(64))
    rows_removed: Mapped[int] = mapped_column(Integer)
    blocked_topic: Mapped[str | None] = mapped_column(String(200), default=None)


class MemoryRecord(BaseModel):
    """A memory as the rest of the code sees it (never an ORM object)."""

    model_config = ConfigDict(from_attributes=True, frozen=True)

    id: int
    driver_id: str
    lineage_id: str
    topic: str
    value: str
    statement: str
    source: EventKind
    valid_from: datetime
    valid_to: datetime | None
    evidence: list[str]


class MemoryNotFound(LookupError):
    """The memory does not exist, is no longer current, or belongs to another driver."""


def _secure_delete(dbapi_connection: Any, _record: Any) -> None:
    # SQLite otherwise leaves deleted rows readable in free pages of the file.
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA secure_delete = ON")
    cursor.close()


class MemoryStore:
    """Database access. Use `driver(driver_id)` to read or change memories."""

    def __init__(self, url: str) -> None:
        is_sqlite = url.startswith("sqlite")
        self.engine = create_async_engine(url, connect_args={"timeout": 30} if is_sqlite else {})
        if is_sqlite:
            event.listen(self.engine.sync_engine, "connect", _secure_delete)
        self._sessions = async_sessionmaker(self.engine, expire_on_commit=False)

    async def create_tables(self) -> None:
        """Create the tables if they do not exist."""
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    async def close(self) -> None:
        """Close all connections."""
        await self.engine.dispose()

    def driver(self, driver_id: str) -> DriverMemory:
        """Memories of one driver."""
        if not driver_id:
            raise ValueError("driver_id is required")
        return DriverMemory(self._sessions, driver_id)


class DriverMemory:
    """Read and change the memories of exactly one driver."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession], driver_id: str) -> None:
        self._sessions = sessions
        self.driver_id = driver_id

    def _own(self) -> Select[tuple[MemoryRow]]:
        return select(MemoryRow).where(MemoryRow.driver_id == self.driver_id)

    async def active(self) -> list[MemoryRecord]:
        """Current memories, oldest first."""
        async with self._sessions() as session:
            rows = await session.scalars(
                self._own().where(MemoryRow.valid_to.is_(None)).order_by(MemoryRow.id))
            return [MemoryRecord.model_validate(r) for r in rows]

    async def everything(self) -> list[MemoryRecord]:
        """Current memories and their old versions."""
        async with self._sessions() as session:
            rows = await session.scalars(self._own().order_by(MemoryRow.valid_from, MemoryRow.id))
            return [MemoryRecord.model_validate(r) for r in rows]

    async def blocked_topics(self) -> set[str]:
        """Topics of learned habits the driver asked to forget."""
        async with self._sessions() as session:
            topics = await session.scalars(select(DeletionRow.blocked_topic).where(
                DeletionRow.driver_id == self.driver_id, DeletionRow.blocked_topic.is_not(None)))
            return {t for t in topics if t}

    async def add(self, *, topic: str, value: str, statement: str, source: EventKind,
                  at: datetime, evidence: list[str]) -> MemoryRecord:
        """Store a new memory."""
        row = MemoryRow(driver_id=self.driver_id, lineage_id=str(uuid.uuid4()), topic=topic,
                        value=value, statement=statement, source=source, valid_from=at,
                        evidence=list(evidence))
        async with self._sessions.begin() as session:
            session.add(row)
        return MemoryRecord.model_validate(row)

    async def update(self, memory_id: int, *, value: str, statement: str, source: EventKind,
                     at: datetime, evidence: list[str], topic: str | None = None) -> MemoryRecord:
        """Close the current version at `at` and store the new one. The old one stays as history."""
        async with self._sessions.begin() as session:
            old = await session.scalar(self._own().where(
                MemoryRow.id == memory_id, MemoryRow.valid_to.is_(None)))
            if old is None:
                raise MemoryNotFound(memory_id)
            old.valid_to = max(at, old.valid_from)
            new = MemoryRow(driver_id=self.driver_id, lineage_id=old.lineage_id,
                            topic=topic or old.topic, value=value, statement=statement,
                            source=source, valid_from=old.valid_to, evidence=list(evidence))
            session.add(new)
        return MemoryRecord.model_validate(new)

    async def delete(self, memory_id: int, *, at: datetime, requested_by: str) -> int:
        """Delete a memory with all its old versions. Returns the number of rows removed."""
        async with self._sessions.begin() as session:
            row = await session.scalar(self._own().where(MemoryRow.id == memory_id))
            if row is None:
                raise MemoryNotFound(memory_id)
            blocked = row.topic if row.source != "chat" else None
            result = await session.execute(delete(MemoryRow).where(
                MemoryRow.driver_id == self.driver_id, MemoryRow.lineage_id == row.lineage_id))
            removed = result.rowcount
            session.add(DeletionRow(driver_id=self.driver_id, deleted_at=at,
                                    requested_by=requested_by, rows_removed=removed,
                                    blocked_topic=blocked))
        return removed
