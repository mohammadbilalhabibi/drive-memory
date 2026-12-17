"""Write the dataset: visible events and hidden truth go to separate folders."""

import hashlib
from collections import Counter
from collections.abc import Iterable
from pathlib import Path

from pydantic import BaseModel

from drivemem.sim.generate import make_driver
from drivemem.sim.models import Driver, Question
from drivemem.sim.questions import make_questions

SEED = 2026
SIZES = {"dev": 20, "test": 30}


def build(seed: int = SEED) -> tuple[list[Driver], list[Question]]:
    """Create all drivers and their questions."""
    drivers: list[Driver] = []
    questions: list[Question] = []
    for split, size in SIZES.items():
        group = [make_driver(i, split, seed) for i in range(size)]
        for i, driver in enumerate(group):
            questions += make_questions(driver, other=group[(i + 1) % size])
        drivers += group
    return drivers, questions


def _write(path: Path, rows: Iterable[BaseModel]) -> str:
    """Write JSON lines and return the file's SHA-256."""
    data = "".join(row.model_dump_json() + "\n" for row in rows).encode()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def write(folder: Path, seed: int = SEED) -> dict:
    """Write the dataset and return a manifest with counts and checksums."""
    drivers, questions = build(seed)
    events = [e for d in drivers for e in d.events]
    return {
        "seed": seed,
        "drivers": dict(Counter(d.split for d in drivers)),
        "events": dict(Counter(e.kind for e in events)),
        "questions": {s: dict(sorted(Counter(q.kind for q in questions if q.split == s).items()))
                      for s in SIZES},
        "sha256": {
            "visible/events.jsonl": _write(folder / "visible/events.jsonl", events),
            "truth/facts.jsonl": _write(
                folder / "truth/facts.jsonl", (f for d in drivers for f in d.facts)),
            "truth/questions.jsonl": _write(folder / "truth/questions.jsonl", questions),
        },
    }
