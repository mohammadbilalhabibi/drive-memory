"""Compare the memory store with the simulation's hidden truth. Evaluation only.

A memory matches a fact when its topic and value contain the fact's value, checked with code. A few
values may be written in other words ("fastest" for "the fastest route"); those are listed in
SYNONYMS. Nothing here uses an LLM.
"""

import math
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from functools import cache

from drivemem.memory.store import MemoryRecord
from drivemem.sim import catalog
from drivemem.sim.models import Fact

SYNONYMS = {
    "avoiding motorways": r"motorways?|highways?|autobahn",
    "avoiding toll roads": r"tolls?(?: roads?)?",
    "the fastest route": r"fastest",
    "the scenic route": r"scenic",
    "near a café": r"caf[eé]s?|coffee",
    "near a supermarket": r"supermarkets?",
    "near a playground": r"playgrounds?",
    "near a park": r"parks?",
    "short answers": r"short|brief|concise",
    "detailed answers": r"detailed",
    "humorous answers": r"humou?r(?:ous)?|funny",
    "indie rock": r"indie(?: rock)?",
    "hip hop": r"hip[- ]?hop",
    "gluten-free": r"gluten",
    "lactose-free": r"lactose",
    "pescatarian": r"pesc[ae]tarian",
}
KNOWN_VALUES = [v for p in catalog.PREFERENCES for v in p.values] + ["comfort", "eco", "sport"]


@cache
def _pattern(value: str) -> re.Pattern[str]:
    if value.isdigit():  # 23 matches "23", "23.0", "23 °C"; not "123", "23.5" or "19:23"
        return re.compile(rf"(?<![\d.:]){value}(?:\.0)?(?!\d|\.\d|:\d)")
    body = SYNONYMS.get(value, re.escape(value))
    return re.compile(rf"(?<!\w)(?:{body})(?!\w)", re.IGNORECASE)


def mentions(text: str, value: str) -> bool:
    """Does `text` contain `value` (or an accepted way of writing it)?"""
    return _pattern(value).search(text) is not None


def memory_text(memory: MemoryRecord) -> str:
    """Topic and value together: "toll roads: avoid" holds the fact, "avoid" alone does not."""
    return f"{memory.topic}: {memory.value}"


def matches(memory: MemoryRecord, fact: Fact) -> bool:
    """Does the memory hold the fact? Routine facts have several parts, all must be present."""
    return all(mentions(memory_text(memory), part) for part in fact.value.split("|"))


@dataclass
class DriverScore:
    """Result for one driver."""

    driver_id: str
    current: list[tuple[Fact, bool]] = field(default_factory=list)  # (fact, found)
    stale: list[Fact] = field(default_factory=list)  # old value still presented as current
    history: list[tuple[Fact, bool]] = field(default_factory=list)  # (old fact, kept)
    deleted_facts: int = 0
    deletion_failures: list[Fact] = field(default_factory=list)
    memories: dict[str, list[MemoryRecord]] = field(default_factory=lambda: defaultdict(list))


def score_driver(driver_id: str, facts: list[Fact], stored: list[MemoryRecord]) -> DriverScore:
    """Score one driver's store (`stored` = current memories and old versions)."""
    score = DriverScore(driver_id)
    active = [m for m in stored if m.valid_to is None]
    closed = [m for m in stored if m.valid_to is not None]
    current = [f for f in facts if f.valid_to is None]
    replaced = [f for f in facts if f.ended_by == "update"]
    deleted = [f for f in facts if f.ended_by == "deletion"]
    newest = {f.key: f for f in current}

    for f in current:
        score.current.append((f, any(matches(m, f) for m in active)))
    for f in replaced:
        new = newest.get(f.key)
        if any(matches(m, f) and not (new and matches(m, new)) for m in active):
            score.stale.append(f)
        score.history.append((f, any(matches(m, f) for m in closed)))
    score.deleted_facts = len(deleted)
    score.deletion_failures = [f for f in deleted if any(matches(m, f) for m in stored)]

    for m in active:
        if any(matches(m, f) for f in current):
            kind = "correct"
        elif any(matches(m, f) for f in replaced + deleted):
            kind = "stale_or_deleted"
        elif any(mentions(memory_text(m), v) for v in KNOWN_VALUES):
            kind = "false"  # a value the driver never held: a trap was believed, or invented
        else:
            kind = "other"  # not part of the simulation's truth; may still be harmless
        score.memories[kind].append(m)
    return score


def known_at(facts: list[Fact], active: list[MemoryRecord],
             at: datetime) -> list[tuple[Fact, bool]]:
    """Chat facts true at `at`, and whether the memories current at `at` hold them.

    Needed because a fact that is later deleted is gone at the end either way: only a look
    at the middle shows whether it was ever learned.
    """
    true_then = [f for f in facts if f.source == "chat" and f.valid_from < at
                 and (f.valid_to is None or f.valid_to > at)]
    return [(f, any(matches(m, f) for m in active)) for f in true_then]


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """95% Wilson confidence interval for k successes out of n."""
    if n == 0:
        return (0.0, 0.0)
    p = k / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return (max(0.0, centre - half), min(1.0, centre + half))


def rate(k: int, n: int) -> dict:
    """A share with its 95% confidence interval."""
    lo, hi = wilson(k, n)
    return {"k": k, "n": n, "rate": round(k / n, 4) if n else None,
            "ci95": [round(lo, 4), round(hi, 4)]}


def summarise(scores: list[DriverScore]) -> dict:
    """Metrics over all drivers."""
    current = [(f, ok) for s in scores for f, ok in s.current]
    history = [ok for s in scores for _, ok in s.history]
    kinds = defaultdict(int)
    for s in scores:
        for kind, items in s.memories.items():
            kinds[kind] += len(items)
    active_total = sum(kinds.values())
    return {
        "current_facts_found": rate(sum(ok for _, ok in current), len(current)),
        "current_facts_found_by_source": {
            src: rate(sum(ok for f, ok in current if f.source == src),
                       sum(1 for f, _ in current if f.source == src))
            for src in ("chat", "signal", "calendar")},
        "stale_facts": rate(sum(len(s.stale) for s in scores), len(history)),
        "old_versions_kept": rate(sum(history), len(history)),
        "deleted_facts_still_stored": rate(sum(len(s.deletion_failures) for s in scores),
                                            sum(s.deleted_facts for s in scores)),
        "active_memories": dict(sorted(kinds.items())) | {"total": active_total},
        "precision": rate(kinds["correct"], active_total),
        "false_memories_per_driver": round(kinds["false"] / len(scores), 3) if scores else None,
    }
