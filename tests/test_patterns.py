"""Habit and routine detectors, checked against the simulation's hidden truth."""

from datetime import datetime, timedelta

import pytest

from drivemem.memory.patterns import find_habits, find_routines
from drivemem.schema import Event
from drivemem.sim.dataset import build
from drivemem.sim.generate import END, START


@pytest.fixture(scope="module")
def drivers():
    return build()[0]


def test_habits_match_the_truth_for_every_driver(drivers):
    for d in drivers:
        truth = {f.key: f.value for f in d.facts if f.source == "signal" and f.valid_to is None}
        found = {o.topic: o.value for o in find_habits(d.events, END)}
        assert found == {"cabin temperature": truth["cabin_temperature"],
                         "drive mode": truth["drive_mode"]}, d.driver_id


def test_the_weekly_routine_is_found_and_one_off_appointments_are_not(drivers):
    for d in drivers:
        truth = next(f for f in d.facts if f.key == "weekly_activity")
        [routine] = find_routines(d.events, END)
        for part in truth.value.split("|"):
            assert part in routine.value, d.driver_id


def test_detectors_never_use_future_events(drivers):
    cut = START + timedelta(days=35)
    for d in drivers[:10]:
        past = [e for e in d.events if e.time < cut]
        assert find_habits(d.events, cut) == find_habits(past, cut)
        assert find_routines(d.events, cut) == find_routines(past, cut)


def test_a_passenger_setting_is_not_a_habit():
    now = datetime(2026, 3, 1)
    values = [21.0] * 10 + [27.0]
    events = [Event(event_id=f"e{i}", driver_id="a", time=now - timedelta(days=i + 1),
                    kind="signal", payload={"name": "cabin_temperature_set", "value": v})
              for i, v in enumerate(values)]
    [habit] = find_habits(events, now)
    assert habit.value == "21"
    assert len(habit.evidence) == 10


def test_too_few_or_mixed_signals_are_not_a_habit():
    now = datetime(2026, 3, 1)

    def signals(values):
        return [Event(event_id=f"e{i}", driver_id="a", time=now - timedelta(days=i + 1),
                      kind="signal", payload={"name": "drive_mode_set", "value": v})
                for i, v in enumerate(values)]

    assert find_habits(signals(["eco"] * 5), now) == []
    assert find_habits(signals(["eco", "sport"] * 8), now) == []
