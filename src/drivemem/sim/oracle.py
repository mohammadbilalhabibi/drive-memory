"""A perfect extractor built from the hidden truth. Evaluation only.

It writes exactly the facts the simulation hid, so a store built with it shows how well the
assistant answers when memory is perfect, separately from how well memory is written.
"""

from collections.abc import Sequence
from datetime import datetime

from drivemem.memory.extractor import Extraction, Operation
from drivemem.memory.store import MemoryRecord
from drivemem.sim import catalog as cat
from drivemem.sim.models import Driver


def _op(action: str, number: int | None, label: str = "", value: str = "") -> Operation:
    return Operation(action=action, about="driver", lasting=True, memory_id=number, topic=label,
                     value=value,
                     statement=f"The driver's {label} is {value}." if value else "")


class Oracle:
    """Extractor that knows, for every chat message, the right change."""

    def __init__(self, driver: Driver) -> None:
        by_id = {e.event_id: e for e in driver.events}
        by_time = {e.time: e for e in driver.events if e.kind == "chat"}
        self.plan: dict[tuple[datetime, str], tuple[str, str, str]] = {}
        for f in driver.facts:
            if f.source != "chat":
                continue
            label = cat.BY_KEY[f.key].label
            said = by_id[f.evidence[0]]
            self.plan[(said.time, str(said.payload["text"]))] = ("set", label, f.value)
            if f.ended_by == "deletion":
                forget = by_time[f.valid_to]
                self.plan[(forget.time, str(forget.payload["text"]))] = ("forget", label, "")

    async def extract(self, text: str, at: datetime,
                      memories: Sequence[MemoryRecord]) -> Extraction:
        """The correct change for this message (usually none)."""
        step = self.plan.get((at, text))
        if step is None:
            return Extraction([])
        action, label, value = step
        number = next((i for i, m in enumerate(memories, 1) if m.topic == label), None)
        if action == "forget":
            return Extraction([_op("delete", number)])
        if number is None:
            return Extraction([_op("add", None, label, value)])
        return Extraction([_op("update", number, label, value)])
