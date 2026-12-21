"""Write path with fake extractors (no LLM calls)."""

from collections import defaultdict
from datetime import datetime, timedelta

from drivemem.memory.extractor import Extraction, Operation
from drivemem.memory.writer import replay
from drivemem.schema import Event
from drivemem.scoring import score_driver, summarise
from drivemem.sim.dataset import build
from drivemem.sim.generate import END
from drivemem.sim.oracle import Oracle

T0 = datetime(2026, 1, 5, 9, 0)


def _chat(i: int, text: str, driver: str = "a") -> Event:
    return Event(event_id=f"{driver}-{i}", driver_id=driver, time=T0 + timedelta(days=i),
                 kind="chat", payload={"text": text})


def _op(action, memory_id=None, topic="", value="", about="driver", lasting=True):  # noqa: ANN001, ANN202
    return Operation(action=action, about=about, lasting=lasting, memory_id=memory_id,
                     topic=topic, value=value, statement=f"{topic} is {value}" if value else "")


class Scripted:
    """Returns fixed operations per message and records what it was shown."""

    def __init__(self, script: dict[str, list[Operation]]) -> None:
        self.script = script
        self.shown: list[list[str]] = []

    async def extract(self, text, at, memories):  # noqa: ANN001, ANN201
        self.shown.append([m.driver_id for m in memories])
        return Extraction(self.script.get(text, []))


async def test_add_update_delete_and_invalid_operations(store):
    extractor = Scripted({
        "I love Thai food.": [_op("add", topic="favourite cuisine", value="Thai")],
        "I love Thai food!": [_op("add", topic="favourite cuisine", value="thai")],  # repeat
        "Greek is my favourite now.": [_op("update", 1, "favourite cuisine", "Greek"),
                                       _op("update", 7, "favourite cuisine", "Indian")],
        "Forget my cuisine.": [_op("delete", 1), _op("delete", 1)],
    })
    events = [_chat(0, "I love Thai food."), _chat(1, "I love Thai food!"),
              _chat(2, "Greek is my favourite now."), _chat(3, "Forget my cuisine.")]
    memory = store.driver("a")
    stats = await replay(memory, events, extractor, END)
    assert (stats.chat_events, stats.added, stats.updated, stats.deleted) == (4, 1, 1, 1)
    assert (stats.skipped, stats.rejected) == (1, 2)  # unknown number 7; second delete
    assert await memory.everything() == []


async def test_the_extractor_only_sees_the_current_drivers_memories(store):
    extractor = Scripted({"I am vegan.": [_op("add", topic="diet", value="vegan")]})
    for driver in ("a", "b"):
        events = [_chat(0, "I am vegan.", driver), _chat(1, "Hello.", driver)]
        await replay(store.driver(driver), events, extractor, END)
    assert extractor.shown == [[], ["a"], [], ["b"]]


async def test_a_perfect_extractor_gets_a_perfect_score(store):
    drivers, _ = build()
    scores = []
    for d in drivers[:20]:
        memory = store.driver(d.driver_id)
        await replay(memory, d.events, Oracle(d), END)
        scores.append(score_driver(d.driver_id, d.facts, await memory.everything()))
    m = summarise(scores)
    assert m["current_facts_found"]["rate"] == 1.0
    assert m["stale_facts"]["k"] == 0
    assert m["old_versions_kept"]["rate"] == 1.0
    assert m["deleted_facts_still_stored"]["k"] == 0
    assert m["precision"]["rate"] == 1.0
    kinds = defaultdict(int, {k: v for k, v in m["active_memories"].items()})
    assert kinds["false"] == kinds["other"] == 0


async def test_checkpoints_see_the_store_as_it_was_then(store):
    extractor = Scripted({"I am vegan.": [_op("add", topic="diet", value="vegan")],
                          "Forget my diet.": [_op("delete", 1)]})
    events = [_chat(0, "I am vegan."), _chat(5, "Forget my diet.")]
    memory = store.driver("a")
    seen: dict[datetime, list[str]] = {}

    async def snapshot(t: datetime) -> None:
        seen[t] = [m.value for m in await memory.active()]

    middle, late = T0 + timedelta(days=2), END - timedelta(days=1)
    await replay(memory, events, extractor, END, [late, middle], snapshot)
    assert seen == {middle: ["vegan"], late: []}


async def test_other_peoples_facts_and_one_time_wishes_are_never_stored(store):
    extractor = Scripted({
        "My brother loves jazz.": [_op("add", topic="music", value="jazz", about="someone else")],
        "Jazz just for today.": [_op("add", topic="music", value="jazz", lasting=False)],
    })
    events = [_chat(0, "My brother loves jazz."), _chat(1, "Jazz just for today.")]
    memory = store.driver("a")
    stats = await replay(memory, events, extractor, END)
    assert (stats.filtered, stats.added) == (2, 0)
    assert await memory.active() == []


async def test_an_update_with_another_topic_becomes_a_new_memory(store):
    extractor = Scripted({
        "I love Thai food.": [_op("add", topic="favourite cuisine", value="Thai")],
        "Short answers, please.": [_op("update", 1, "answer style", "short")],
    })
    events = [_chat(0, "I love Thai food."), _chat(1, "Short answers, please.")]
    memory = store.driver("a")
    stats = await replay(memory, events, extractor, END)
    assert (stats.redirected, stats.updated) == (1, 0)
    assert sorted(m.value for m in await memory.active()) == ["Thai", "short"]


async def test_a_second_memory_with_the_same_topic_replaces_the_first(store):
    extractor = Scripted({
        "I like the scenic route.": [_op("add", topic="route preference", value="scenic")],
        "Avoid tolls from now on.": [_op("add", topic="Route preference", value="no tolls")],
    })
    events = [_chat(0, "I like the scenic route."), _chat(1, "Avoid tolls from now on.")]
    memory = store.driver("a")
    stats = await replay(memory, events, extractor, END)
    assert (stats.added, stats.merged) == (1, 1)
    assert [m.value for m in await memory.active()] == ["no tolls"]
    assert [m.value for m in await memory.everything()] == ["scenic", "no tolls"]


async def test_a_message_that_deletes_more_than_three_memories_deletes_none(store):
    from drivemem.memory.writer import WriteStats, apply_changes
    memory = store.driver("a")
    for i in range(5):
        await memory.add(topic=f"t{i}", value="v", statement="s", source="chat", at=T0,
                         evidence=[])
    shown, stats = await memory.active(), WriteStats()
    ops = [_op("delete", memory_id=n) for n in (1, 2, 3, 4, 4)] + [_op("add", None, "x", "y")]
    await apply_changes(memory, ops, shown, _chat(1, "erase"), stats)
    assert len(await memory.active()) == 6  # nothing deleted; the add still happens
    assert (stats.bulk_refused, stats.deleted, stats.added) == (4, 0, 1)
