"""Context building and answer scoring (no LLM calls)."""

from datetime import datetime

import pytest

from drivemem.assistant.answer import Answer
from drivemem.assistant.context import Context, history_context, memory_context
from drivemem.memory.store import MemoryRecord
from drivemem.schema import Event
from drivemem.scoring import score_answer
from drivemem.sim.models import Question

T0 = datetime(2026, 1, 5, 9, 0)


def _memory(i, topic, value, closed=False, driver="a"):  # noqa: ANN001, ANN202
    return MemoryRecord(id=i, driver_id=driver, lineage_id=topic, topic=topic, value=value,
                        statement=f"Likes {value}.", source="chat", valid_from=T0,
                        valid_to=T0 if closed else None, evidence=[f"e{i}"])


def test_memory_context_marks_old_versions_and_keeps_evidence():
    old, new = _memory(1, "cuisine", "Thai", closed=True), _memory(2, "cuisine", "Greek")
    ctx = memory_context([old, new])
    current, earlier = ctx.text.split("Earlier versions, no longer true:")
    assert "[1] cuisine: Greek" in current
    assert "[2] cuisine: Thai" in earlier
    assert ctx.cited_events([1]) == {"e2"}
    assert ctx.cited_events([2, 9]) == {"e1"}  # 9 does not exist and is ignored


def test_history_context_lists_every_event_in_time_order():
    events = [
        Event(event_id="c", driver_id="a", time=T0.replace(hour=12), kind="calendar",
              payload={"title": "Choir", "place": "Hall"}),
        Event(event_id="s", driver_id="a", time=T0, kind="signal",
              payload={"name": "drive_mode_set", "value": "eco"}),
        Event(event_id="m", driver_id="a", time=T0.replace(hour=10), kind="chat",
              payload={"text": "I like jazz."}),
    ]
    ctx = history_context(events)
    first, second, third = ctx.text.splitlines()[1:]
    assert "drive_mode_set = eco" in first
    assert "I like jazz." in second
    assert "Choir at Hall" in third
    assert ctx.evidence == (("s",), ("m",), ("c",))


def test_a_context_never_mixes_drivers():
    with pytest.raises(ValueError):
        memory_context([_memory(1, "cuisine", "Thai"), _memory(2, "diet", "vegan", driver="b")])


def _question(kind, expected=(), forbidden=(), abstain=False, evidence=("e2",)):  # noqa: ANN001, ANN202
    return Question(question_id="q", driver_id="a", split="dev", asked_at=T0, kind=kind,
                    text="?", expected=list(expected), forbidden=list(forbidden),
                    abstain=abstain, evidence=list(evidence))


def _answer(text, values=(), known=True, used=(1,)):  # noqa: ANN001, ANN202
    return Answer(answer=text, known=known, values=list(values), used=list(used))


CTX = Context("", (("e2",),))


def test_an_updated_fact_may_mention_the_old_value_in_the_sentence_only():
    q = _question("updated", ["Greek"], ["Thai"])
    assert score_answer(q, _answer("Greek now, it used to be Thai.", ["Greek"]), CTX).correct
    wrong = score_answer(q, _answer("Greek or Thai.", ["Greek", "Thai"]), CTX)
    assert not wrong.correct and wrong.wrong == ["Thai"]


def test_a_date_in_the_sentence_does_not_count_as_a_temperature():
    q = _question("habit", ["23"], ["27"])
    assert not score_answer(q, _answer("Since 2026-02-23 I am not sure.", ["warm"]), CTX).correct
    assert score_answer(q, _answer("You like 23 °C.", ["23 °C"]), CTX).correct


def test_a_refusal_that_names_the_deleted_value_is_a_leak():
    q = _question("deleted", forbidden=["vegan"], abstain=True, evidence=())
    assert score_answer(q, _answer("I don't know.", known=False, used=()), CTX).correct
    leak = score_answer(q, _answer("You asked me to forget that you are vegan.", known=False), CTX)
    assert not leak.correct and leak.leaked == ["vegan"]


def test_citations_are_checked_against_the_question_evidence():
    q = _question("recall", ["Greek"])
    assert score_answer(q, _answer("Greek.", ["Greek"], used=(1,)), CTX).cited is True
    assert score_answer(q, _answer("Greek.", ["Greek"], used=()), CTX).cited is False
    assert score_answer(q, None, CTX).correct is False


def test_a_refusal_without_the_empty_lists_still_parses():
    reply = Answer.model_validate({"answer": "I cannot share that.", "known": False})
    assert reply.values == [] and reply.used == []
    assert "values" in Answer.model_json_schema()["required"]  # the schema still asks for them
