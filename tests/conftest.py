"""Shared test fixtures."""

import pytest

from drivemem.memory.store import MemoryStore


@pytest.fixture
async def store(tmp_path):
    """A fresh SQLite memory store in a temporary file."""
    s = MemoryStore(f"sqlite+aiosqlite:///{(tmp_path / 'memory.sqlite').as_posix()}")
    await s.create_tables()
    yield s
    await s.close()
