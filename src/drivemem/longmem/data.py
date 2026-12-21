"""LongMemEval questions: a fixed sample, split into what the pipeline sees and the answers.

The visible part keeps each question, its date and the chat sessions before it, without the
benchmark's marks of which turns hold the answer. The answers, question types and original
ids go to a separate truth file that only the judge reads.
"""

import json
import random
from collections import defaultdict
from collections.abc import Iterable, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel


class Turn(BaseModel):
    """One message of a chat session."""

    role: Literal["user", "assistant"]
    content: str


class Session(BaseModel):
    """One chat session with its date."""

    session_id: str
    date: datetime
    turns: list[Turn]


class LmeQuestion(BaseModel):
    """What the pipeline sees: the question, when it is asked, and the chat history."""

    qid: str
    question: str
    asked_at: datetime
    sessions: list[Session]  # oldest first


class LmeTruth(BaseModel):
    """What only the judge sees."""

    qid: str
    question_id: str  # the benchmark's own id
    question_type: str
    question: str
    answer: str
    abstention: bool
    answer_session_ids: list[str]  # neutral ids, as in the visible file
    session_ids: dict[str, str]  # neutral id -> the benchmark's own id


def parse_date(text: str) -> datetime:
    """The benchmark's dates look like '2023/05/30 (Tue) 23:40'."""
    return datetime.strptime(f"{text[:10]} {text[-5:]}", "%Y/%m/%d %H:%M")


def sample(items: Sequence[dict[str, Any]], n: int, seed: int,
           exclude: Iterable[str] = ()) -> list[dict[str, Any]]:
    """n questions in proportion to the question types (largest remainder), fixed seed."""
    skip = set(exclude)
    by_type: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in items:
        if item["question_id"] not in skip:
            by_type[item["question_type"]].append(item)
    total = sum(len(v) for v in by_type.values())
    shares = {t: n * len(v) / total for t, v in sorted(by_type.items())}
    counts = {t: int(s) for t, s in shares.items()}
    for t in sorted(shares, key=lambda t: (counts[t] - shares[t], t))[: n - sum(counts.values())]:
        counts[t] += 1
    rng = random.Random(seed)
    picked = [q for t in sorted(by_type) for q in rng.sample(by_type[t], counts[t])]
    return sorted(picked, key=lambda q: q["question_id"])


def split(item: dict[str, Any], qid: str) -> tuple[LmeQuestion, LmeTruth]:
    """The visible question and its truth. Sessions are sorted by date and get neutral ids
    (the benchmark's ids name the sessions that hold the answer); answer marks are dropped."""
    raw = sorted(zip(item["haystack_session_ids"], item["haystack_dates"],
                     item["haystack_sessions"], strict=True),
                 key=lambda x: parse_date(x[1]))  # stable: same-time sessions keep their order
    original = {f"{qid}-s{i:02d}": sid for i, (sid, _, _) in enumerate(raw, 1)}  # ids repeat
    sessions = [Session(session_id=new, date=parse_date(date),
                        turns=[Turn(role=t["role"], content=t["content"]) for t in turns])
                for new, (_, date, turns) in zip(original, raw, strict=True)]
    visible = LmeQuestion(qid=qid, question=item["question"],
                          asked_at=parse_date(item["question_date"]), sessions=sessions)
    answers = set(item["answer_session_ids"])
    truth = LmeTruth(qid=qid, question_id=item["question_id"],
                     question_type=item["question_type"], question=item["question"],
                     answer=str(item["answer"]), abstention=item["question_id"].endswith("_abs"),
                     answer_session_ids=[new for new, sid in original.items() if sid in answers],
                     session_ids=original)
    return visible, truth


def write_jsonl(path: Path, rows: Iterable[BaseModel]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(r.model_dump_json() + "\n" for r in rows), encoding="utf-8")


def read_questions(path: Path) -> list[LmeQuestion]:
    return [LmeQuestion.model_validate_json(x) for x in path.read_text("utf-8").split("\n") if x]


def read_truth(path: Path) -> dict[str, LmeTruth]:
    rows = [LmeTruth.model_validate_json(x) for x in path.read_text("utf-8").split("\n") if x]
    return {t.qid: t for t in rows}


def load_release(path: Path) -> list[dict[str, Any]]:
    """One of the benchmark's JSON files (a list of questions)."""
    return json.loads(path.read_text("utf-8"))


def render_session(session: Session) -> str:
    """A session as text, for prompts."""
    lines = [f"Chat session of {session.date:%Y-%m-%d %a %H:%M}:"]
    lines += [f"{t.role}: {t.content}" for t in session.turns]
    return "\n".join(lines)
