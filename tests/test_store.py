"""History, deletion and driver separation in the memory store."""

from datetime import datetime, timedelta

import pytest

from drivemem.memory.extractor import Operation
from drivemem.memory.patterns import Observation
from drivemem.memory.store import MemoryNotFound
from drivemem.memory.writer import WriteStats, apply_changes, sync_patterns
from drivemem.schema import Event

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


def _chat(driver: str, event_id: str, text: str) -> Event:
    return Event(event_id=event_id, driver_id=driver, time=T0, kind="chat", payload={"text": text})


async def test_delete_also_removes_the_messages_it_was_learned_from(store, tmp_path):
    memory, other = store.driver("a"), store.driver("b")
    await memory.add_events([_chat("a", "e1", "I love Zanzibarian food."),
                             _chat("a", "e2", "Now I prefer Quokkaish food."),
                             _chat("a", "e9", "Open the window.")])
    await other.add_events([_chat("b", "b1", "I love Zanzibarian food too.")])
    first = await _add(memory, "Zanzibarian")
    await memory.update(first.id, value="Quokkaish", statement="Likes Quokkaish.",
                        source="chat", at=T0 + timedelta(days=1), evidence=["e2"])
    await memory.delete(first.id, at=T0 + timedelta(days=2), requested_by="e3")
    assert [e.event_id for e in await memory.events(["e1", "e2", "e9"])] == ["e9"]
    assert len(await other.events(["b1"])) == 1  # another driver's events are untouched
    log = await memory.deletions()
    assert (log[0].rows_removed, log[0].events_removed) == (2, 2)
    await store.close()
    data = (tmp_path / "memory.sqlite").read_bytes()
    assert b"Quokkaish" not in data and data.count(b"Zanzibarian") == 1  # only driver b's


async def test_events_are_scoped_to_one_driver(store):
    alice, bob = store.driver("alice"), store.driver("bob")
    await alice.add_events([_chat("alice", "a1", "My partner is Lena.")])
    assert await bob.events(["a1"]) == []
    with pytest.raises(ValueError):
        await bob.add_events([_chat("alice", "a2", "planted")])


async def test_erase_removes_everything_of_one_driver(store):
    alice, bob = store.driver("alice"), store.driver("bob")
    for d in (alice, bob):
        await d.add_events([_chat(d.driver_id, f"{d.driver_id}-1", "hello")])
        await _add(d, "Thai")
    assert await alice.erase(at=T0, requested_by="driver") == 1
    assert await alice.everything() == [] and await alice.count_events() == 0
    assert len(await bob.everything()) == 1 and await bob.count_events() == 1


async def test_a_corrected_memory_is_still_updated_by_chat(store):
    memory = store.driver("a")
    first = await _add(memory, "Thai")
    await memory.update(first.id, value="Greek", statement="Corrected.", source="correction",
                        at=T0 + timedelta(days=1), evidence=["c1"])
    shown = await memory.active()
    stats = WriteStats()
    op = Operation(action="add", about="driver", lasting=True, memory_id=None,
                   topic="favourite cuisine", value="Indian", statement="Likes Indian.")
    await apply_changes(memory, [op], shown, _chat("a", "e5", "I like Indian now."), stats)
    assert stats.merged == 1 and [m.value for m in await memory.active()] == ["Indian"]
