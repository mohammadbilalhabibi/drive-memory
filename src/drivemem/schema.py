"""Data shapes shared by the simulator and the memory pipeline."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel

# "correction": the driver fixed a memory by hand (web page or API).
EventKind = Literal["chat", "signal", "calendar", "correction"]
# Memories found by the habit and routine detectors rather than told by the driver.
LEARNED_SOURCES: frozenset[str] = frozenset({"signal", "calendar"})


class Event(BaseModel):
    """Something the car observed (chat message, car signal, calendar entry) or a correction."""

    event_id: str
    driver_id: str
    time: datetime
    kind: EventKind
    payload: dict[str, str | int | float]
