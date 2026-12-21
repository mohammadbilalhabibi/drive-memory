"""Write path: replay a driver's events in time order and keep the memory store up to date.

Chat messages go through the extractor. Habits and routines are recomputed once a week (and at
the end) from the events seen so far, so nothing is ever learned from the future.
"""

from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from drivemem.llm import Usage
from drivemem.memory.extractor import Extractor, Operation
from drivemem.memory.patterns import Observation, find_habits, find_routines
from drivemem.memory.store import DriverMemory, MemoryNotFound, MemoryRecord
from drivemem.schema import LEARNED_SOURCES, Event

# One message may delete at most this many memories. A "forget" request names one subject
# (one memory in every recorded dev run); erasing everything has its own form with a typed
# confirmation, so text in a message cannot wipe the memory.
MAX_DELETES_PER_MESSAGE = 3


def bulk_deletes(operations: Iterable[Operation], shown: Sequence[MemoryRecord]) -> int:
    """Memories a message would delete, if more than allowed (else 0)."""
    targets = {op.memory_id for op in operations if op.action == "delete"
               and op.memory_id is not None and 1 <= op.memory_id <= len(shown)}
    return len(targets) if len(targets) > MAX_DELETES_PER_MESSAGE else 0


@dataclass
class WriteStats:
    """Counts of what the write path did."""

    chat_events: int = 0
    added: int = 0
    updated: int = 0
    deleted: int = 0
    skipped: int = 0  # repeats of a current memory
    rejected: int = 0  # invalid memory numbers or empty values
    filtered: int = 0  # about someone else, or a one-time wish
    redirected: int = 0  # "update" of a memory with another topic, stored as a new memory
    merged: int = 0  # "add" for a topic that already has a current memory, stored as update
    errors: int = 0  # LLM call failed or returned unreadable output
    bulk_refused: int = 0  # deletes not done: one message asked for more than allowed
    usage: Usage = field(default_factory=Usage)
    latencies_s: list[float] = field(default_factory=list)
    error_messages: list[str] = field(default_factory=list)
    filtered_examples: list[str] = field(default_factory=list)

    def merge(self, other: "WriteStats") -> None:
        """Add another driver's counts to these."""
        for name in ("chat_events", "added", "updated", "deleted", "skipped", "rejected",
                     "filtered", "redirected", "merged", "errors", "bulk_refused"):
            setattr(self, name, getattr(self, name) + getattr(other, name))
        self.usage = self.usage + other.usage
        self.latencies_s += other.latencies_s
        self.error_messages += other.error_messages
        self.filtered_examples += other.filtered_examples


def _same(a: str, b: str) -> bool:
    return a.strip().casefold() == b.strip().casefold()


async def _add(memory: DriverMemory, op: Operation, event: Event, stats: WriteStats) -> None:
    """Add a memory, keeping one current chat memory per topic."""
    if not op.value.strip() or not op.topic.strip():
        stats.rejected += 1
        return
    current = await memory.active()
    if any(_same(m.topic, op.topic) and _same(m.value, op.value) for m in current):
        stats.skipped += 1
        return
    same_topic = [m for m in current
                  if m.source not in LEARNED_SOURCES and _same(m.topic, op.topic)]
    if same_topic:  # a new value for a known topic replaces the old one (kept as history)
        await memory.update(same_topic[-1].id, value=op.value.strip(),
                            statement=op.statement.strip(), source="chat", at=event.time,
                            evidence=[event.event_id])
        stats.merged += 1
        return
    await memory.add(topic=op.topic.strip(), value=op.value.strip(),
                     statement=op.statement.strip(), source="chat", at=event.time,
                     evidence=[event.event_id])
    stats.added += 1


async def apply_changes(memory: DriverMemory, operations: Iterable[Operation],
                        shown: Sequence[MemoryRecord], event: Event, stats: WriteStats) -> None:
    """Apply the extractor's changes. `shown` is the numbered list the extractor saw.

    Rules enforced here, whatever the model says: nothing about other people or one-time
    wishes is stored, an update must name the same topic as the memory it changes, each
    topic has at most one current memory, and one message deletes at most
    MAX_DELETES_PER_MESSAGE memories (more: none).
    """
    operations = list(operations)
    too_many = bulk_deletes(operations, shown)
    stats.bulk_refused += too_many
    for op in operations:
        if op.action == "delete" and too_many:
            continue
        if op.action != "delete" and (op.about != "driver" or not op.lasting):
            stats.filtered += 1
            stats.filtered_examples.append(
                f"{event.event_id} [{op.about}, lasting={op.lasting}] {op.topic}: {op.value}")
            continue
        if op.action == "add":
            await _add(memory, op, event, stats)
            continue
        if op.memory_id is None or not 1 <= op.memory_id <= len(shown):
            stats.rejected += 1
            continue
        target = shown[op.memory_id - 1]
        try:
            if op.action == "delete":
                await memory.delete(target.id, at=event.time, requested_by=event.event_id)
                stats.deleted += 1
            elif not _same(op.topic, target.topic):
                stats.redirected += 1
                await _add(memory, op, event, stats)
            elif not op.value.strip():
                stats.rejected += 1
            elif _same(op.value, target.value):
                stats.skipped += 1
            else:
                await memory.update(target.id, value=op.value.strip(),
                                    statement=op.statement.strip(), source="chat",
                                    at=event.time, evidence=[event.event_id])
                stats.updated += 1
        except MemoryNotFound:  # already changed by an earlier operation for this message
            stats.rejected += 1


async def sync_patterns(memory: DriverMemory, observations: Iterable[Observation],
                        stats: WriteStats) -> None:
    """Store new habits and routines; replace one whose value changed (old one kept as history).

    A pattern that is not clear at the moment is left as it is, not deleted.
    """
    blocked = await memory.blocked_topics()
    current = {(m.source, m.topic): m for m in await memory.active()}
    for obs in observations:
        if obs.topic in blocked:
            continue
        old = current.get((obs.source, obs.topic))
        if old is None:
            await memory.add(topic=obs.topic, value=obs.value, statement=obs.statement,
                             source=obs.source, at=obs.since, evidence=list(obs.evidence))
            stats.added += 1
        elif old.value != obs.value:
            await memory.update(old.id, value=obs.value, statement=obs.statement,
                                source=obs.source, at=obs.since, evidence=list(obs.evidence))
            stats.updated += 1


def _next_monday(t: datetime) -> datetime:
    day = t.replace(hour=0, minute=0, second=0, microsecond=0)
    return day + timedelta(days=7 - day.weekday())


async def replay(memory: DriverMemory, events: Iterable[Event], extractor: Extractor,
                 now: datetime, checkpoints: Sequence[datetime] = (),
                 on_checkpoint: Callable[[datetime], Awaitable[None]] | None = None,
                 ) -> WriteStats:
    """Process one driver's events before `now` in time order.

    `on_checkpoint(t)` is called once all events before each checkpoint time t are processed,
    so an evaluation can look at the store as it was at that moment.
    """
    stats = WriteStats()
    ordered = sorted((e for e in events if e.time < now and e.driver_id == memory.driver_id),
                     key=lambda e: e.time)
    pending = sorted(t for t in checkpoints if t < now)
    seen: list[Event] = []

    async def patterns(at: datetime) -> None:
        await sync_patterns(memory, [*find_habits(seen, at), *find_routines(seen, at)], stats)

    next_run = _next_monday(ordered[0].time) if ordered else now
    for event in ordered:
        while event.time >= next_run:
            await patterns(next_run)
            next_run += timedelta(weeks=1)
        while pending and event.time >= pending[0]:
            if on_checkpoint:
                await on_checkpoint(pending[0])
            pending.pop(0)
        seen.append(event)
        if event.kind != "chat":
            continue
        stats.chat_events += 1
        shown = await memory.active()
        result = await extractor.extract(str(event.payload.get("text", "")), event.time, shown)
        stats.usage = stats.usage + result.usage
        stats.latencies_s.append(result.latency_s)
        if result.error:
            stats.errors += 1
            stats.error_messages.append(f"{event.event_id}: {result.error}")
        await apply_changes(memory, result.operations, shown, event, stats)
    for t in pending:
        if on_checkpoint:
            await on_checkpoint(t)
    await patterns(now)
    return stats
