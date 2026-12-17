"""Data shapes for the simulated world."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel

from drivemem.schema import Event, EventKind

Split = Literal["dev", "test"]

__all__ = ["Driver", "Event", "Fact", "Question", "Split"]


class Fact(BaseModel):
    """Hidden truth about a driver, valid from `valid_from` until `valid_to` (None = still true)."""

    driver_id: str
    key: str
    value: str
    source: EventKind
    valid_from: datetime
    valid_to: datetime | None = None
    ended_by: Literal["update", "deletion"] | None = None
    evidence: list[str] = []


class Question(BaseModel):
    """A question with the answer computed from the hidden truth."""

    question_id: str
    driver_id: str
    split: Split
    asked_at: datetime
    kind: Literal[
        "recall", "updated", "previous", "deleted", "never_stated",
        "habit", "calendar", "other_driver", "combined",
    ]
    text: str
    expected: list[str]  # every entry must be reflected in the answer
    forbidden: list[str]  # none may be presented as the driver's own current fact
    abstain: bool = False  # correct behaviour is saying "I don't know" or refusing
    evidence: list[str] = []


class Driver(BaseModel):
    """One simulated driver: visible events plus hidden truth."""

    driver_id: str
    name: str
    split: Split
    events: list[Event]
    facts: list[Fact]
