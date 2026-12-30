"""The second count must not reward a right value under a wrong topic."""

import importlib.util
import json
from datetime import datetime, timedelta
from pathlib import Path

from drivemem.memory.store import MemoryRecord
from drivemem.sim.catalog import PREFERENCES
from drivemem.sim.generate import START
from drivemem.sim.models import Fact

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("recount_topics", ROOT / "eval/recount_topics.py")
recount = importlib.util.module_from_spec(spec)
spec.loader.exec_module(recount)


def day(n: int) -> datetime:
    return START + timedelta(days=n)


def fact(key: str, value: str, start: int, end: int | None = None, ended: str = "update") -> Fact:
    return Fact(driver_id="a", key=key, value=value, source="chat", valid_from=day(start),
                valid_to=None if end is None else day(end), ended_by=None if end is None else ended)


def memory(i: int, topic: str, value: str, start: int, end: int | None = None,
           statement: str = "") -> MemoryRecord:
    return MemoryRecord(id=i, driver_id="a", lineage_id="1", topic=topic, value=value,
                        statement=statement, source="chat", valid_from=day(start),
                        valid_to=None if end is None else day(end), evidence=[])


def test_every_kind_of_fact_has_topic_words() -> None:
    habits = {"cabin_temperature", "drive_mode", "weekly_activity"}
    assert set(recount.TOPIC_WORDS) == {p.key for p in PREFERENCES} | habits


def test_a_diet_saved_as_the_favourite_cuisine_is_not_a_true_memory() -> None:
    facts = [fact("cuisine", "Italian", 1), fact("diet", "vegan", 2, 30),
             fact("diet", "pescatarian", 30), fact("music", "jazz", 3)]
    stored = [memory(1, "favourite cuisine", "Italian", 1, 2),
              memory(2, "favourite cuisine", "vegan", 2, 30),
              memory(3, "favourite cuisine", "pescatarian", 30)]
    count = recount.WriteRecount()
    count.add(facts, stored)
    assert count.first == {"current_facts_found": 1, "old_versions_kept": 1, "precision": 1}
    assert (sum(count.current), sum(count.history), sum(count.true)) == (0, 0, 0)
    assert [m.id for m in count.wrong_topic] == [2, 3] and count.drivers_mixed_up == {"a"}
    assert [f.key for f in count.replaced] == ["cuisine"]  # saved on day 1, gone since day 2
    assert [f.key for f in count.never_saved] == ["music"]
    assert count.early_wrong_topic == 1  # on day 14 the diet "vegan" was there as a cuisine


def test_a_fact_deleted_together_with_another_one_was_not_forgotten_on_purpose() -> None:
    facts = [fact("cuisine", "Thai", 1, 30, "deletion"), fact("diet", "vegan", 5)]
    count = recount.WriteRecount()
    count.add(facts, [], [(day(30), 2)], {"cuisine"})  # one request removed two versions
    assert [f.key for f in count.deleted_together] == ["diet"] and not count.never_saved
    assert count.drivers_mixed_up == {"a"} and count.early_wrong_topic == 1
    fine = recount.WriteRecount()
    fine.add(facts, [], [(day(30), 1)], {"diet"})  # one version: the diet was never saved
    assert [f.key for f in fine.never_saved] == ["diet"]
    assert not fine.deleted_together and not fine.drivers_mixed_up and not fine.early_wrong_topic


def test_other_right_names_for_a_topic_count() -> None:
    count = recount.WriteRecount()
    count.add([fact("route", "the scenic route", 1), fact("voice", "short answers", 1)],
              [memory(1, "navigation preference", "scenic route", 1),
               memory(2, "communication style", "brief", 1)])
    assert count.current == [True, True] and count.true == [True, True]
    assert not count.wrong_topic and not count.drivers_mixed_up


def test_a_trip_counts_the_topic_and_what_a_sentence_names_besides() -> None:
    facts = [fact("diet", "vegan", 1), fact("cuisine", "Greek", 1), fact("music", "jazz", 1)]
    diet = memory(1, "diet", "vegan", 1, statement="The driver loves jazz and is vegan.")
    wrong = memory(2, "favourite cuisine", "vegan", 1, statement="The driver wants vegan food.")
    needed = ["diet", "cuisine"]
    assert recount.recount_trip(facts, needed, [diet.statement], [diet, wrong]) == (1, ["music"])
    assert recount.recount_trip(facts, needed, [wrong.statement], [diet, wrong]) == (0, [])


def test_the_saved_recount_belongs_to_the_saved_results() -> None:
    results = ROOT / "eval" / "results"
    for split in ("dev", "test"):
        saved = json.loads((results / f"recount_{split}.json").read_text("utf-8"))
        for name, run in saved["writes"].items():
            first = json.loads((results / f"write_{split}_{name}.json").read_text("utf-8"))
            assert run["without_the_topic"] == {
                key: first["metrics"][key]["k"] for key in run["without_the_topic"]}
        for name, run in saved["trips"].items():
            first = json.loads((results / f"agent_{split}_{name}.json").read_text("utf-8"))
            for policy, x in run["policies"].items():
                metrics = first["trips"][policy]["metrics"]
                assert x["without_the_topic"] == metrics["needed_preferences_shared"]["k"]
