"""History, deletion and driver separation in the memory store."""

from datetime import datetime, timedelta

import pytest

from drivemem.memory.patterns import Observation
from drivemem.memory.store import MemoryNotFound
from drivemem.memory.writer import WriteStats, sync_patterns

T0 = datetime(2026, 1, 5, 9, 0)


async def _add(memory, value: str, topic: str = "favourite cuisine"):
    return await memory.add(topic=topic, value=value, statement=f"Likes {value}.",
                            source="chat", at=T0, evidence=["e1"])


async def test_update_keeps_the_old_version_as_history(store):
    memory = store.driver("a")
    first = await _add(memory, "Thai")
    later = T0 + timedelta(days=3)
    second = await memory.update(first.id, value="Greek", statement="Likes Greek.",
                                 source="chat", at=later, evidence=["e2"])
    assert [m.value for m in await memory.active()] == ["Greek"]
    assert [(m.value, m.valid_to) for m in await memory.everything()] == [
        ("Thai", later), ("Greek", None)]
    assert second.lineage_id == first.lineage_id
    with pytest.raises(MemoryNotFound):  # an old version cannot be updated again
        await memory.update(first.id, value="Indian", statement="", source="chat", at=later,
                            evidence=[])


async def test_one_driver_cannot_see_or_change_another_drivers_memories(store):
    alice, bob = store.driver("alice"), store.driver("bob")
    secret = await _add(alice, "Thai")
    assert await bob.active() == []
    assert await bob.everything() == []
    with pytest.raises(MemoryNotFound):
        await bob.update(secret.id, value="Greek", statement="", source="chat", at=T0,
                         evidence=[])
    with pytest.raises(MemoryNotFound):
        await bob.delete(secret.id, at=T0, requested_by="e9")
    assert [m.value for m in await alice.active()] == ["Thai"]


async def test_delete_removes_every_version_and_the_bytes_on_disk(store, tmp_path):
    memory = store.driver("a")
    first = await _add(memory, "Zanzibarian")
    await memory.update(first.id, value="Quokkaish", statement="Likes Quokkaish.",
                        source="chat", at=T0 + timedelta(days=1), evidence=["e2"])
    assert await memory.delete(first.id, at=T0 + timedelta(days=2), requested_by="e3") == 2
    assert await memory.everything() == []
    await store.close()
    data = (tmp_path / "memory.sqlite").read_bytes()
    assert b"Zanzibarian" not in data
    assert b"Quokkaish" not in data


async def test_a_forgotten_habit_is_not_learned_again(store):
    memory = store.driver("a")
    habit = Observation("drive mode", "eco", "Usually eco.", "signal", T0, ("e1",))
    await sync_patterns(memory, [habit], WriteStats())
    [stored] = await memory.active()
    await memory.delete(stored.id, at=T0, requested_by="e9")
    await sync_patterns(memory, [habit], WriteStats())
    assert await memory.active() == []
