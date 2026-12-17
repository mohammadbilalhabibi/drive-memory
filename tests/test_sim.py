"""The answers are only useful if they really follow from the visible events."""

import json
from collections import Counter
from pathlib import Path

import pytest

from drivemem.sim import catalog as cat
from drivemem.sim.dataset import build, write
from drivemem.sim.generate import END, START

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def world():
    return build()


def test_same_seed_same_data_and_manifest_is_current(tmp_path):
    first, second = write(tmp_path / "a"), write(tmp_path / "b")
    assert first == second
    assert first["sha256"] != write(tmp_path / "c", seed=1)["sha256"]
    assert first == json.loads((ROOT / "eval/dataset_manifest.json").read_text("utf-8"))


def test_events_are_ordered_unique_and_in_range(world):
    drivers, _ = world
    ids = [e.event_id for d in drivers for e in d.events]
    assert len(ids) == len(set(ids))
    for d in drivers:
        times = [e.time for e in d.events]
        assert times == sorted(times)
        assert times[0] >= START and times[-1] < END


def test_chat_evidence_contains_the_value(world):
    drivers, _ = world
    for d in drivers:
        events = {e.event_id: e for e in d.events}
        for f in (f for f in d.facts if f.source == "chat"):
            assert f.evidence
            for i in f.evidence:
                assert f.value in events[i].payload["text"]
                assert events[i].time == f.valid_from


def test_one_active_fact_per_key(world):
    for d in world[0]:
        active = Counter(f.key for f in d.facts if f.valid_to is None)
        assert max(active.values()) == 1


def test_habits_can_be_recovered_from_signals(world):
    """A simple 'most common value in the last four weeks' must find the hidden habit."""
    for d in world[0]:
        active = {f.key: f.value for f in d.facts if f.valid_to is None}
        for key, name in (("cabin_temperature", "cabin_temperature_set"),
                          ("drive_mode", "drive_mode_set")):
            seen = [e.payload["value"] for e in d.events
                    if e.payload.get("name") == name and (END - e.time).days < 28]
            top = Counter(seen).most_common(1)[0][0]
            assert top == (float(active[key]) if key == "cabin_temperature" else active[key])


def test_weekly_activity_is_the_only_repeated_appointment(world):
    for d in world[0]:
        titles = Counter(e.payload["title"] for e in d.events if e.kind == "calendar")
        repeated = [t for t, n in titles.items() if n > 1]
        fact = next(f for f in d.facts if f.key == "weekly_activity")
        assert repeated == [fact.value.split("|")[0]]


def test_questions_are_consistent(world):
    drivers, questions = world
    own = {d.driver_id: {e.event_id for e in d.events} for d in drivers}
    assert len({q.question_id for q in questions}) == len(questions)
    for q in questions:
        assert q.abstain != bool(q.expected)
        assert not set(q.expected) & set(q.forbidden)
        assert q.abstain or q.evidence
        assert set(q.evidence) <= own[q.driver_id]


def test_dev_and_test_wording_do_not_overlap():
    for p in cat.PREFERENCES:
        for group in (p.state, p.change):
            assert not set(group["dev"]) & set(group["test"])
        assert p.ask["dev"] != p.ask["test"]
    assert not set(cat.SMALL_TALK["dev"]) & set(cat.SMALL_TALK["test"])
