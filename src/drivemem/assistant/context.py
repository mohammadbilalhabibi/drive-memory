"""Build what the assistant may read about one driver.

Each numbered entry keeps the ids of the events behind it, so an answer that cites entries can
be traced back to what the driver actually said or did.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from drivemem.memory.store import MemoryRecord
from drivemem.schema import Event


@dataclass(frozen=True)
class Context:
    """Text for the prompt, plus the evidence event ids of entry 1, 2, ..."""

    text: str
    evidence: tuple[tuple[str, ...], ...] = ()
    memories: tuple[MemoryRecord, ...] = ()  # entry n is memories[n - 1] (memory contexts only)

    def cited_events(self, numbers: Sequence[int]) -> set[str]:
        """Event ids behind the cited entry numbers (invalid numbers are ignored)."""
        return {e for n in numbers if 1 <= n <= len(self.evidence) for e in self.evidence[n - 1]}


def _single_driver(items: Sequence[MemoryRecord] | Sequence[Event]) -> None:
    if len({x.driver_id for x in items}) > 1:
        raise ValueError("a context must hold exactly one driver's data")


def memory_context(memories: Sequence[MemoryRecord]) -> Context:
    """Current memories first, then old versions, clearly marked as no longer true."""
    _single_driver(memories)
    current = [m for m in memories if m.valid_to is None]
    earlier = sorted((m for m in memories if m.valid_to is not None), key=lambda m: m.valid_from)
    lines, evidence, ordered = ["Memories about the driver (current):"], [], [*current, *earlier]
    for m in current:
        evidence.append(tuple(m.evidence))
        lines.append(f"[{len(evidence)}] {m.topic}: {m.value}. {m.statement} "
                     f"(since {m.valid_from:%Y-%m-%d}, learned from {m.source})")
    if not current:
        lines.append("(none)")
    if earlier:
        lines += ["", "Earlier versions, no longer true:"]
        for m in earlier:
            evidence.append(tuple(m.evidence))
            lines.append(f"[{len(evidence)}] {m.topic}: {m.value} "
                         f"(from {m.valid_from:%Y-%m-%d} until {m.valid_to:%Y-%m-%d})")
    return Context("\n".join(lines), tuple(evidence), tuple(ordered))


def describe_event(event: Event) -> str:
    """One line describing an event, for prompts and for showing sources."""
    p = event.payload
    if event.kind == "chat":
        return f'driver said: "{p.get("text", "")}"'
    if event.kind == "signal":
        return f"car setting: {p.get('name', '')} = {p.get('value', '')}"
    if event.kind == "correction":
        return f"driver corrected: {p.get('topic', '')} = {p.get('value', '')}"
    return f"calendar: {p.get('title', '')} at {p.get('place', '')}"


def history_context(events: Sequence[Event]) -> Context:
    """Baseline: every raw event of the driver, oldest first."""
    _single_driver(events)
    ordered = sorted(events, key=lambda e: e.time)
    lines = ["Everything the car recorded about the driver, oldest first:"]
    lines += [f"[{i}] {e.time:%Y-%m-%d %a %H:%M} {describe_event(e)}"
              for i, e in enumerate(ordered, 1)]
    if not ordered:
        lines.append("(nothing)")
    return Context("\n".join(lines), tuple((e.event_id,) for e in ordered))


def empty_context() -> Context:
    """Baseline: the assistant knows nothing about the driver."""
    return Context("Nothing is known about the driver.")
