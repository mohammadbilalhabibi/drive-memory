"""Find habits in car signals and weekly routines in the calendar, with plain statistics.

No LLM is used here: counting is cheaper, gives the same result every time, and cannot be
talked into anything by text in a calendar entry.
"""

from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta

from drivemem.schema import Event, EventKind

HABIT_WINDOW = timedelta(days=28)
HABIT_MIN_COUNT = 8  # at least this many uses of the same setting in the window
HABIT_MIN_SHARE = 0.6  # and at least this share of all uses of that signal
ROUTINE_WINDOW = timedelta(weeks=8)
ROUTINE_MIN_WEEKS = 3  # same title, place, weekday and time in this many different weeks
MAX_TEXT = 100  # calendar text is untrusted; keep only a short piece of it
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")

SIGNAL_TEXT = {
    "cabin_temperature_set": ("cabin temperature", "The driver usually sets the cabin to {v} °C."),
    "drive_mode_set": ("drive mode", "The driver usually drives in {v} mode."),
}


@dataclass(frozen=True)
class Observation:
    """A pattern found in the events, ready to be stored as a memory."""

    topic: str
    value: str
    statement: str
    source: EventKind
    since: datetime
    evidence: tuple[str, ...]


def _format(value: str | int | float) -> str:
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _clean(text: str | int | float) -> str:
    return " ".join(str(text).split())[:MAX_TEXT]


def find_habits(events: Iterable[Event], now: datetime) -> list[Observation]:
    """Settings the driver chose most of the time in the last four weeks before `now`."""
    by_signal: dict[str, list[Event]] = defaultdict(list)
    for e in events:
        if e.kind == "signal" and now - HABIT_WINDOW <= e.time < now:
            by_signal[str(e.payload["name"])].append(e)

    found = []
    for name, group in sorted(by_signal.items()):
        value, count = Counter(_format(e.payload["value"]) for e in group).most_common(1)[0]
        if count < HABIT_MIN_COUNT or count / len(group) < HABIT_MIN_SHARE:
            continue
        support = [e for e in group if _format(e.payload["value"]) == value]
        label = name.removesuffix("_set").replace("_", " ")
        topic, template = SIGNAL_TEXT.get(
            name, (label, f"The driver usually sets the {label} to {{v}}."))
        found.append(Observation(topic, value, template.format(v=value), "signal",
                                 support[0].time, tuple(e.event_id for e in support)))
    return found


def find_routines(events: Iterable[Event], now: datetime) -> list[Observation]:
    """Calendar entries that repeat on the same weekday, time and place in several weeks."""
    groups: dict[tuple[str, str, int, str], list[Event]] = defaultdict(list)
    for e in events:
        if e.kind == "calendar" and now - ROUTINE_WINDOW <= e.time < now:
            key = (_clean(e.payload.get("title", "")), _clean(e.payload.get("place", "")),
                   e.time.weekday(), e.time.strftime("%H:%M"))
            groups[key].append(e)

    found = []
    for (title, place, weekday, clock), group in sorted(groups.items()):
        weeks = {e.time.isocalendar()[:2] for e in group}
        if not title or len(weeks) < ROUTINE_MIN_WEEKS:
            continue
        value = f"{title} every {WEEKDAYS[weekday]} at {clock} at {place}"
        found.append(Observation(f"weekly routine: {title}", value, f"The driver has {value}.",
                                 "calendar", group[0].time, tuple(e.event_id for e in group)))
    return found
