"""Data shapes shared by the simulator and the memory pipeline."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel

EventKind = Literal["chat", "signal", "calendar"]


class Event(BaseModel):
    """Something the car observed: a chat message, a car signal or a calendar entry."""

    event_id: str
    driver_id: str
    time: datetime
    kind: EventKind
    payload: dict[str, str | int | float]
