"""The scorer must not reward wrong memories or punish correct wording."""

from datetime import datetime

from drivemem.memory.store import MemoryRecord
from drivemem.scoring import mentions, score_driver, wilson
from drivemem.sim.models import Fact

T0 = datetime(2026, 1, 5)


def test_value_matching():
    assert mentions("23 °C", "23")
    assert mentions("23.0", "23")
    assert not mentions("123", "23")
    assert not mentions("23.5", "23")
    assert not mentions("choir every Friday at 19:00", "19")  # a clock time is not 19 °C
    assert not mentions("at 18:19", "19")
    assert mentions("fastest route", "the fastest route")
    assert mentions("Café nearby", "near a café")
    assert not mentions("parking garage", "near a park")
    assert not mentions("vegetarian", "vegan")
    assert mentions("Hip-hop", "hip hop")
    assert mentions("You climb every Monday", "climbing")
    assert not mentions("climber", "climbing")


def _memory(i: int, topic: str, value: str, closed: bool = False) -> MemoryRecord:
    return MemoryRecord(id=i, driver_id="a", lineage_id=str(i), topic=topic, value=value,
                        statement="", source="chat", valid_from=T0,
                        valid_to=T0 if closed else None, evidence=[])


def test_stale_false_and_other_memories_are_counted():
    facts = [
        Fact(driver_id="a", key="cuisine", value="Thai", source="chat", valid_from=T0,
             valid_to=T0, ended_by="update"),
        Fact(driver_id="a", key="cuisine", value="Greek", source="chat", valid_from=T0),
        Fact(driver_id="a", key="music", value="jazz", source="chat", valid_from=T0,
             valid_to=T0, ended_by="deletion"),
    ]
    stored = [
        _memory(1, "favourite cuisine", "Thai"),  # old value still current: stale
        _memory(2, "diet", "pescatarian"),  # a colleague's diet believed: false
        _memory(3, "workplace", "office"),  # not in the truth: other
        _memory(4, "music", "jazz", closed=True),  # deleted fact still stored
    ]
    score = score_driver("a", facts, stored)
    assert score.current == [(facts[1], False)]
    assert score.stale == [facts[0]]
    assert score.deletion_failures == [facts[2]]
    assert {k: len(v) for k, v in score.memories.items()} == {
        "stale_or_deleted": 1, "false": 1, "other": 1}


def test_wilson_interval():
    assert wilson(0, 0) == (0.0, 0.0)
    lo, hi = wilson(5, 10)
    assert lo < 0.5 < hi
    assert wilson(10, 10)[1] == 1.0


def test_topic_and_value_are_read_together():
    fact = Fact(driver_id="a", key="route", value="avoiding toll roads", source="chat",
                valid_from=T0)
    score = score_driver("a", [fact], [_memory(1, "toll road preference", "avoid")])
    assert score.current == [(fact, True)]
