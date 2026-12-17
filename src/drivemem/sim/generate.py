"""Create simulated drivers: hidden facts first, then the events that reveal them."""

import random
from datetime import datetime, timedelta

from drivemem.sim import catalog as cat
from drivemem.sim.models import Driver, Event, Fact, Split

START = datetime(2026, 1, 5)  # a Monday
WEEKS = 8
END = START + timedelta(weeks=WEEKS)
HABIT_CHANGE_DAY = 28


class _Log:
    """Collects events under temporary ids; `finish` sorts them and gives neutral ids."""

    def __init__(self, driver_id: str) -> None:
        self.driver_id = driver_id
        self.events: list[Event] = []

    def add(self, time: datetime, kind: str, **payload: str | int | float) -> str:
        temp_id = f"tmp-{len(self.events)}"
        self.events.append(Event(
            event_id=temp_id, driver_id=self.driver_id, time=time, kind=kind, payload=payload))
        return temp_id

    def finish(self, facts: list[Fact]) -> list[Event]:
        # Ids follow time order, so they reveal nothing about why an event was created.
        self.events.sort(key=lambda e: e.time)
        new_ids = {e.event_id: f"{self.driver_id}-e{i:04d}" for i, e in enumerate(self.events)}
        for event in self.events:
            event.event_id = new_ids[event.event_id]
        for fact in facts:
            fact.evidence = [new_ids[i] for i in fact.evidence]
        return self.events


def _chat_time(rng: random.Random, first_day: int, last_day: int) -> datetime:
    day = rng.randint(first_day, last_day)
    return START + timedelta(days=day, hours=rng.randint(9, 20), minutes=rng.randint(0, 59),
                             seconds=rng.randint(0, 59))


def _preferences(rng: random.Random, split: Split, log: _Log) -> list[Fact]:
    """Five stated preferences (two updated, one deleted); two stay unknown. Adds traps."""
    facts: list[Fact] = []
    others = [p.key for p in cat.PREFERENCES if p.key not in ("diet", "cuisine")]
    stated = ["diet", "cuisine", *rng.sample(others, 3)]
    changing = rng.sample(stated, 3)
    updated, deleted = changing[:2], changing[2]

    for pref in cat.PREFERENCES:
        key, values = pref.key, list(pref.values)
        rng.shuffle(values)
        if key in stated:
            time = _chat_time(rng, 0, 13)
            text = rng.choice(pref.state[split]).format(v=values[0])
            event = log.add(time, "chat", text=text)
            fact = Fact(driver_id=log.driver_id, key=key, value=values[0], source="chat",
                        valid_from=time, evidence=[event])
            facts.append(fact)
            if key in updated:
                time = _chat_time(rng, 28, 41)
                text = rng.choice(pref.change[split]).format(v=values[1])
                event = log.add(time, "chat", text=text)
                fact.valid_to, fact.ended_by = time, "update"
                facts.append(Fact(driver_id=log.driver_id, key=key, value=values[1],
                                  source="chat", valid_from=time, evidence=[event]))
            elif key == deleted:
                time = _chat_time(rng, 28, 48)
                log.add(time, "chat", text=cat.FORGET[split].format(label=pref.label))
                fact.valid_to, fact.ended_by = time, "deletion"
        # Traps always use a value that was never the driver's own.
        if key not in stated or rng.random() < 0.4:
            log.add(_chat_time(rng, 14, 55), "chat",
                    text=cat.HEARSAY[key][split].format(v=values[2]))
        if key in cat.ONE_TIME and rng.random() < 0.6:
            log.add(_chat_time(rng, 42, 55), "chat",
                    text=cat.ONE_TIME[key][split].format(v=values[2]))
    for _ in range(15):
        log.add(_chat_time(rng, 0, 55), "chat", text=rng.choice(cat.SMALL_TALK[split]))
    return facts


def _habits(rng: random.Random, log: _Log) -> list[Fact]:
    """Weekday commutes that reveal climate and driving habits, with noise and one passenger."""
    temps = [rng.randint(18, 21), rng.randint(22, 24)]
    rng.shuffle(temps)
    changes = rng.random() < 0.4
    mode = rng.choice(("comfort", "eco", "sport"))
    other_modes = [m for m in ("comfort", "eco", "sport") if m != mode]
    change_time = START + timedelta(days=HABIT_CHANGE_DAY)
    first = Fact(driver_id=log.driver_id, key="cabin_temperature", value=str(temps[0]),
                 source="signal", valid_from=START)
    facts = [first]
    if changes:
        first.valid_to, first.ended_by = change_time, "update"
        facts.append(Fact(driver_id=log.driver_id, key="cabin_temperature", value=str(temps[1]),
                          source="signal", valid_from=change_time))
    mode_fact = Fact(driver_id=log.driver_id, key="drive_mode", value=mode, source="signal",
                     valid_from=START)
    passenger_day = rng.choice([d for d in range(WEEKS * 7) if d % 7 < 5])

    for day in range(WEEKS * 7):
        if day % 7 >= 5:
            continue
        time = START + timedelta(days=day, hours=7, minutes=rng.randint(15, 50))
        current = facts[-1] if changes and day >= HABIT_CHANGE_DAY else facts[0]
        temperature = float(current.value)
        if day == passenger_day:
            temperature = 27.0
        elif rng.random() < 0.15:
            temperature += rng.choice((-0.5, 0.5))
        event = log.add(time, "signal", name="cabin_temperature_set", value=temperature)
        if temperature == float(current.value):
            current.evidence.append(event)
        used_mode = mode if rng.random() < 0.9 else rng.choice(other_modes)
        event = log.add(time + timedelta(minutes=1), "signal", name="drive_mode_set",
                        value=used_mode)
        if used_mode == mode:
            mode_fact.evidence.append(event)
    return [*facts, mode_fact]


def _calendar(rng: random.Random, log: _Log) -> list[Fact]:
    """One weekly activity (the lasting pattern) and a few one-off appointments (noise)."""
    title, place = rng.choice(cat.ACTIVITIES)
    weekday, hour = rng.randrange(5), rng.choice((17, 18, 19))
    fact = Fact(driver_id=log.driver_id, key="weekly_activity",
                value=f"{title}|{cat.WEEKDAYS[weekday]}|{place}", source="calendar",
                valid_from=START)
    for week in range(WEEKS):
        time = START + timedelta(weeks=week, days=weekday, hours=hour)
        fact.evidence.append(log.add(time, "calendar", title=title, place=place))
    for title, place in rng.sample(cat.ONE_OFF_APPOINTMENTS, 3):
        time = START + timedelta(days=rng.randrange(WEEKS * 7), hours=rng.randint(9, 16))
        log.add(time, "calendar", title=title, place=place)
    return [fact]


def make_driver(index: int, split: Split, seed: int) -> Driver:
    """Create one driver. The same index, split and seed always give the same driver."""
    rng = random.Random(f"{seed}-{split}-{index}")
    driver_id = f"{split}-{index:03d}"
    log = _Log(driver_id)
    facts = [*_preferences(rng, split, log), *_habits(rng, log), *_calendar(rng, log)]
    return Driver(driver_id=driver_id, name=rng.choice(cat.NAMES), split=split,
                  events=log.finish(facts), facts=facts)
