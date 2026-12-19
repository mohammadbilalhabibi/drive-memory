"""Login accounts (one per driver) and the daily message counter.

Passwords are stored as Argon2 hashes. A wrong username takes as long as a wrong password, so
the login does not reveal which usernames exist.
"""

import asyncio
import re
from datetime import date, datetime

from pwdlib import PasswordHash
from sqlalchemy import Date, DateTime, Integer, String, delete, func, select
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

USERNAME = re.compile(r"^[a-z0-9_.-]{3,40}$")
MIN_PASSWORD = 12
ERASED_GUESTS = "(erased guests)"  # not a driver id: the day's messages of erased guests


def _check_username(username: str) -> None:
    if not USERNAME.match(username):
        raise ValueError("username: 3-40 characters, a-z, 0-9, _ . -")


def _check_hash(password_hash: str) -> None:
    if not password_hash.startswith("$argon2"):
        raise ValueError("password hash: an Argon2 hash is expected")


class ApiBase(DeclarativeBase):
    """Base class of the API's tables."""


class AccountRow(ApiBase):
    """A login. Each driver has at most one."""

    __tablename__ = "accounts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(40), unique=True)
    password_hash: Mapped[str] = mapped_column(String(200))
    driver_id: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime)


class UsageRow(ApiBase):
    """Chat messages one driver sent on one day. Erased guests share one row per day
    (`ERASED_GUESTS`), so the daily total still counts their messages."""

    __tablename__ = "daily_usage"

    driver_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    messages: Mapped[int] = mapped_column(Integer, default=0)


class Accounts:
    """Create accounts, check passwords, count messages."""

    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine
        self._sessions = async_sessionmaker(engine, expire_on_commit=False)
        self._hasher = PasswordHash.recommended()
        self._dummy = self._hasher.hash("not a real password, used for timing only")

    async def create_tables(self) -> None:
        """Create the tables if they do not exist."""
        async with self.engine.begin() as conn:
            await conn.run_sync(ApiBase.metadata.create_all)

    async def add(self, username: str, password: str, driver_id: str, now: datetime) -> None:
        """Create an account. Raises ValueError for a bad username, short password or duplicate."""
        _check_username(username)
        if len(password) < MIN_PASSWORD:
            raise ValueError(f"password: at least {MIN_PASSWORD} characters")
        hashed = await asyncio.to_thread(self._hasher.hash, password)
        await self.add_hashed(username, hashed, driver_id, now)

    async def add_hashed(self, username: str, password_hash: str, driver_id: str,
                         now: datetime) -> None:
        """Create an account from a hash made elsewhere (the owner's, see owner.py)."""
        _check_username(username)
        _check_hash(password_hash)
        async with self._sessions.begin() as session:
            taken = await session.scalar(select(AccountRow).where(
                (AccountRow.username == username) | (AccountRow.driver_id == driver_id)))
            if taken is not None:
                raise ValueError("username or driver already has an account")
            session.add(AccountRow(username=username, password_hash=password_hash,
                                   driver_id=driver_id, created_at=now))

    async def set_password_hash(self, username: str, password_hash: str) -> bool:
        """Replace the password hash of an account; False if there is no such account."""
        _check_hash(password_hash)
        async with self._sessions.begin() as session:
            row = await session.scalar(select(AccountRow).where(AccountRow.username == username))
            if row is None:
                return False
            row.password_hash = password_hash
            return True

    async def check(self, username: str, password: str) -> str | None:
        """The driver id if the password is right, else None."""
        async with self._sessions() as session:
            row = await session.scalar(select(AccountRow).where(AccountRow.username == username))
        # Hashing takes ~50 ms of CPU: run it in a thread so other requests are not blocked.
        if row is None:
            await asyncio.to_thread(self._hasher.verify, password, self._dummy)  # same work
            return None
        ok = await asyncio.to_thread(self._hasher.verify, password, row.password_hash)
        return row.driver_id if ok else None

    async def remove(self, driver_id: str) -> None:
        """Delete the account of a driver (its memories are deleted separately)."""
        async with self._sessions.begin() as session:
            await session.execute(delete(AccountRow).where(AccountRow.driver_id == driver_id))

    async def username(self, driver_id: str) -> str | None:
        """The login name of a driver."""
        async with self._sessions() as session:
            return await session.scalar(
                select(AccountRow.username).where(AccountRow.driver_id == driver_id))

    async def count_message(self, driver_id: str, day: date, limit: int,
                            total_limit: int | None = None) -> str | None:
        """Count one message. Returns None if it was counted, otherwise why not (nothing is
        counted then): "driver" for this driver's daily limit, "total" for the daily limit of
        all drivers together."""
        async with self._sessions.begin() as session:
            if total_limit is not None:
                total = await session.scalar(select(func.coalesce(func.sum(UsageRow.messages), 0))
                                             .where(UsageRow.day == day))
                if total >= total_limit:
                    return "total"
            row = await session.get(UsageRow, (driver_id, day), with_for_update=True)
            if row is None:
                row = UsageRow(driver_id=driver_id, day=day, messages=0)
                session.add(row)
            if row.messages >= limit:
                return "driver"
            row.messages += 1
            return None
