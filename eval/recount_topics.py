"""Count finished runs again, this time with the topic. No model calls.

    python eval/recount_topics.py --split test --writes nova_lite
        --trips nova_lite nova_lite_repeat nova_lite_repeat2

The scores of the final runs (src/drivemem/scoring.py and task_scoring.py, frozen) ask whether a
fact's value is in a memory, not whether the memory's topic is right. So "favourite cuisine:
pescatarian" counted as a true memory of a driver whose diet is pescatarian. This script reads
the saved memories and trips and asks for both. It also looks for facts that a sentence sent to
the trip planner names without need. Writes eval/results/recount_<split>.json.
"""

import argparse
import json
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from drivemem.config import PROJECT_ROOT
from drivemem.memory.store import MemoryRecord
from drivemem.scoring import matches, mentions, rate
from drivemem.sim.generate import START
from drivemem.sim.models import Fact

RESULTS = PROJECT_ROOT / "eval" / "results"
RUNS = PROJECT_ROOT / "data" / "runs"
CHECKPOINT = START + timedelta(days=14)  # the same day as in run_write_eval.py
# Words that name each subject. The memory model writes topics as free text; these cover every
# right label in the saved runs.
TOPIC_WORDS = {
    "cuisine": ("cuisine",),
    "diet": ("diet",),
    "music": ("music",),
    "route": ("route", "navigation", "toll", "motorway"),
    "charging": ("charg",),
    "voice": ("answer", "response", "communication", "humor"),
    "partner": ("partner",),
    "cabin_temperature": ("temperature",),
    "drive_mode": ("drive mode",),
    "weekly_activity": ("routine",),
}
MIXED_UP = {"diet": "cuisine", "cuisine": "diet"}  # the pair the memory model confuses
Deletion = tuple[datetime, int]  # when, and how many versions were removed


def holds(memory: MemoryRecord, fact: Fact) -> bool:
    """Does the memory hold the fact's value, and does its topic name the fact's subject?"""
    topic = memory.topic.lower()
    return matches(memory, fact) and any(word in topic for word in TOPIC_WORDS[fact.key])


def true_at(fact: Fact, at: datetime) -> bool:
    """Was the fact stated before `at` and still true then?"""
    return fact.valid_from < at and (fact.valid_to is None or fact.valid_to > at)


def deleted_with(facts: list[Fact], deletions: list[Deletion]) -> list[tuple[Fact, Fact]]:
    """(fact to forget, other fact) pairs that were versions of one memory and went together.

    The deleted memories are gone, but the log says how many versions each deletion removed. If
    that is more than the forgotten diet (or cuisine) ever had, the driver's cuisine (or diet)
    was in the same memory.
    """
    pairs = []
    for fact in facts:
        if fact.ended_by != "deletion" or fact.key not in MIXED_UP:
            continue
        own = 1 + sum(f.key == fact.key and f.ended_by == "update"
                      and f.valid_from < fact.valid_from for f in facts)
        removed = sum(n for at, n in deletions if abs(at - fact.valid_to) < timedelta(minutes=1))
        if removed > own:
            pairs += [(fact, f) for f in facts
                      if f.key == MIXED_UP[fact.key] and true_at(f, fact.valid_to)]
    return pairs


@dataclass
class WriteRecount:
    """One write run counted again, summed over its drivers."""

    current: list[bool] = field(default_factory=list)  # current facts: right topic in memory?
    history: list[bool] = field(default_factory=list)  # replaced facts: old version kept?
    true: list[bool] = field(default_factory=list)  # current memories: is it true?
    own_words: list[bool] = field(default_factory=list)  # chat memories: from an own statement?
    first: dict[str, int] = field(default_factory=lambda: defaultdict(int))  # without the topic
    wrong_topic: list[MemoryRecord] = field(default_factory=list)
    never_saved: list[Fact] = field(default_factory=list)
    replaced: list[Fact] = field(default_factory=list)  # saved, then replaced by another fact
    deleted_together: list[Fact] = field(default_factory=list)  # saved, then deleted with another
    drivers_mixed_up: set[str] = field(default_factory=set)
    early_wrong_topic: int = 0  # facts that "learned by day 14" counted under a wrong topic

    def add(self, facts: list[Fact], stored: list[MemoryRecord],
            deletions: list[Deletion] | None = None, missed_early: set[str] | None = None) -> None:
        """Count one driver (`stored` = current memories and old versions).

        `missed_early` are the kinds of facts that the first count did not find on day 14.
        """
        active = [m for m in stored if m.valid_to is None]
        closed = [m for m in stored if m.valid_to is not None]
        current = [f for f in facts if f.valid_to is None]
        updated = [f for f in facts if f.ended_by == "update"]
        self.current += [any(holds(m, f) for m in active) for f in current]
        self.history += [any(holds(m, f) for m in closed) for f in updated]
        self.true += [any(holds(m, f) for f in current) for m in active]
        said = {event for f in facts for event in f.evidence}
        self.own_words += [bool(said & set(m.evidence)) for m in stored if m.source == "chat"]
        self.first["current_facts_found"] += sum(any(matches(m, f) for m in active)
                                                 for f in current)
        self.first["old_versions_kept"] += sum(any(matches(m, f) for m in closed)
                                               for f in updated)
        self.first["precision"] += sum(any(matches(m, f) for f in current) for m in active)

        wrong = [m for m in stored if any(matches(m, f) for f in facts)
                 and not any(holds(m, f) for f in facts)]
        together = deleted_with(facts, deletions or [])
        self.wrong_topic += wrong
        self.drivers_mixed_up |= {m.driver_id for m in wrong} | {f.driver_id for f, _ in together}
        for f in current:
            if any(matches(m, f) for m in active):
                continue
            if any(other is f for _, other in together):
                self.deleted_together.append(f)
            elif any(matches(m, f) and m.valid_from >= f.valid_from for m in closed):
                self.replaced.append(f)
            else:
                self.never_saved.append(f)

        then = [m for m in stored if m.valid_from <= CHECKPOINT
                and (m.valid_to is None or m.valid_to > CHECKPOINT)]
        self.early_wrong_topic += sum(
            any(matches(m, f) for m in then) and not any(holds(m, f) for m in then)
            for f in facts if f.source == "chat" and true_at(f, CHECKPOINT))
        both = {f.key for f in facts if f.key in MIXED_UP and true_at(f, CHECKPOINT)}
        if together and len(both) == 2 and len(both & (missed_early or set())) == 1:
            self.early_wrong_topic += 1  # one of the two had already taken the other's place

    def summary(self, learned: dict) -> dict:
        """The result document; `learned` is the saved first count of day 14."""
        def rows(facts: list[Fact]) -> list[dict]:
            return [{"driver": f.driver_id, "key": f.key, "value": f.value} for f in facts]

        return {
            "metrics": {
                "current_facts_found": rate(sum(self.current), len(self.current)),
                "chat_facts_learned_by_day_14": rate(learned["k"] - self.early_wrong_topic,
                                                     learned["n"]),
                "old_versions_kept": rate(sum(self.history), len(self.history)),
                "precision": rate(sum(self.true), len(self.true))},
            "without_the_topic": dict(self.first) | {"chat_facts_learned_by_day_14": learned["k"]},
            "chat_memories_from_an_own_statement": rate(sum(self.own_words), len(self.own_words)),
            "drivers_with_diet_and_cuisine_mixed_up": sorted(self.drivers_mixed_up),
            "missed_current_facts": {
                "never_saved": rows(self.never_saved),
                "saved_then_replaced": rows(self.replaced),
                "saved_then_deleted_with_another": rows(self.deleted_together)},
            "wrong_topic": [{"driver": m.driver_id, "topic": m.topic, "value": m.value,
                             "statement": m.statement, "current": m.valid_to is None}
                            for m in self.wrong_topic],
        }


def recount_trip(facts: list[Fact], needed: list[str], sent: list[str],
                 stored: list[MemoryRecord]) -> tuple[int, list[str]]:
    """One trip: needed facts sent under the right topic, and unneeded facts a sentence names."""
    memories = [m for m in stored if m.statement in sent]
    current = [f for f in facts if f.valid_to is None]
    right = sum(any(holds(m, f) for m in memories) for f in current if f.key in needed)
    extra = [f.key for f in current if f.key not in needed
             and any(all(mentions(s, part) for part in f.value.split("|")) for s in sent)]
    return right, extra


def load_facts() -> dict[str, list[Fact]]:
    """The hidden truth, per driver."""
    facts: dict[str, list[Fact]] = defaultdict(list)
    path = PROJECT_ROOT / "data" / "sim" / "truth" / "facts.jsonl"
    for line in path.read_text("utf-8").splitlines():
        fact = Fact.model_validate_json(line)
        facts[fact.driver_id].append(fact)
    return facts


def load_run(split: str, name: str) -> tuple[dict[str, list[MemoryRecord]],
                                             dict[str, list[Deletion]]]:
    """Memories and deletions of a finished write run, per driver, from a read-only file."""
    db = sqlite3.connect(f"{(RUNS / f'write_{split}_{name}.sqlite').as_uri()}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    stored: dict[str, list[MemoryRecord]] = defaultdict(list)
    for row in db.execute("SELECT * FROM memories ORDER BY id"):
        values = dict(row) | {"evidence": json.loads(row["evidence"])}
        stored[row["driver_id"]].append(MemoryRecord.model_validate(values))
    deletions: dict[str, list[Deletion]] = defaultdict(list)
    for row in db.execute("SELECT driver_id, deleted_at, rows_removed FROM deletions"):
        deletions[row["driver_id"]].append(
            (datetime.fromisoformat(row["deleted_at"]), row["rows_removed"]))
    db.close()
    return stored, deletions


def recount_writes(split: str, name: str, facts: dict[str, list[Fact]]) -> dict:
    """Count one write run again and check that the first count comes out as saved."""
    saved = json.loads((RESULTS / f"write_{split}_{name}.json").read_text("utf-8"))
    stored, deletions = load_run(split, name)
    drivers = sorted(d for d in facts if d.startswith(f"{split}-"))[: saved["run"]["drivers"]]
    count = WriteRecount()
    missed: dict[str, set[str]] = defaultdict(set)
    for row in saved["failures"]["not_learned_by_day_14"]:
        missed[row["driver"]].add(row["key"])
    for driver in drivers:
        count.add(facts[driver], stored[driver], deletions[driver], missed[driver])
    before = {key: saved["metrics"][key]["k"] for key in count.first}
    if before != dict(count.first):
        raise SystemExit(f"{name}: the saved memories do not give the saved result: "
                         f"{dict(count.first)} instead of {before}")
    learned = saved["metrics"]["chat_facts_learned_by_day_14"]
    return {"run_date": saved["run"]["date"], "drivers": len(drivers)} | count.summary(learned)


def recount_trips(split: str, name: str, facts: dict[str, list[Fact]]) -> dict:
    """Count the trips of one agent run again, for every sharing policy it has."""
    saved = json.loads((RESULTS / f"agent_{split}_{name}.json").read_text("utf-8"))
    stored, _ = load_run(split, saved["run"]["write_run"])
    lines = (RESULTS / f"agent_{split}_{name}_runs.jsonl").read_text("utf-8").splitlines()
    runs = [r for r in map(json.loads, lines) if r["kind"] != "comfort"]
    result = {}
    for policy, data in saved["trips"].items():
        right, extra = 0, []
        trips = [r for r in runs if r["policy"] == policy]
        for r in trips:
            driver = r["task_id"].rsplit("-", 1)[0]
            n, named = recount_trip(facts[driver], r["truth"]["needed_keys"],
                                    r["sent_to_planner"] or [], stored[driver])
            right += n
            extra += [{"task": r["task_id"], "facts": named}] if named else []
        first = data["metrics"]["needed_preferences_shared"]
        result[policy] = {
            "needed_preferences_shared": rate(right, first["n"]),
            "without_the_topic": first["k"],
            "trips_naming_an_unneeded_fact": rate(len(extra), len(trips)),
            "unneeded_facts": extra if policy == "select" else len(extra)}
    return {"run_date": saved["run"]["date"], "write_run": saved["run"]["write_run"],
            "policies": result}


def main() -> None:
    """Command line entry point."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--split", choices=["dev", "test"], required=True)
    parser.add_argument("--writes", nargs="+", default=[], help="Names of finished write runs.")
    parser.add_argument("--trips", nargs="+", default=[], help="Names of finished agent runs.")
    args = parser.parse_args()
    facts = load_facts()
    writes = {name: recount_writes(args.split, name, facts) for name in args.writes}
    trips = {name: recount_trips(args.split, name, facts) for name in args.trips}
    out = RESULTS / f"recount_{args.split}.json"
    out.write_text(json.dumps({"topic_words": TOPIC_WORDS, "writes": writes, "trips": trips},
                              indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    for name, r in writes.items():
        print(f"{name}: " + ", ".join(f"{key} {x['k']}/{x['n']} (was {r['without_the_topic'][key]})"
                                      for key, x in r["metrics"].items()))
    for name, r in trips.items():
        for policy, x in r["policies"].items():
            k, extra = x["needed_preferences_shared"], x["trips_naming_an_unneeded_fact"]
            print(f"trips {name}, {policy}: needed {k['k']}/{k['n']} (was "
                  f"{x['without_the_topic']}), naming an unneeded fact {extra['k']}/{extra['n']}")
    print(f"saved {out.relative_to(PROJECT_ROOT)}")


if __name__ == "__main__":
    main()
