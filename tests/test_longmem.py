"""LongMemEval mode: sampling, hiding the answers, the session write path, the judge prompts."""

from datetime import datetime
from typing import Any

from drivemem.longmem.answer import history_text, memory_text
from drivemem.longmem.data import Session, Turn, parse_date, sample, split
from drivemem.longmem.extract import SessionExtraction, SessionOperation, replay_sessions
from drivemem.longmem.judge import TEMPLATES, is_yes, judge_prompt, reply_text


def _item(qid: str, qtype: str, **extra: Any) -> dict[str, Any]:
    return {"question_id": qid, "question_type": qtype, "question": "Where did I go?",
            "question_date": "2023/05/30 (Tue) 23:40", "answer": 3,
            "haystack_session_ids": ["answer_1", "sharegpt_x", "answer_1"],
            "haystack_dates": ["2023/05/20 (Sat) 02:21", "2023/05/01 (Mon) 10:00",
                               "2023/05/25 (Thu) 09:00"],
            "haystack_sessions": [
                [{"role": "user", "content": "I went to Rome.", "has_answer": True}],
                [{"role": "user", "content": "Hi"}, {"role": "assistant", "content": "Hello"}],
                [{"role": "user", "content": "Back from Rome.", "has_answer": True}]],
            "answer_session_ids": ["answer_1"], **extra}


def test_the_sample_follows_the_question_types_and_never_changes() -> None:
    items = [_item(f"a{i}", "multi-session") for i in range(60)]
    items += [_item(f"b{i}", "knowledge-update") for i in range(30)]
    items += [_item(f"c{i}", "single-session-user") for i in range(10)]
    first = sample(items, 10, seed=1)
    assert [q["question_id"] for q in first] == [q["question_id"] for q in sample(items, 10, 1)]
    kinds = [q["question_type"] for q in first]
    assert (kinds.count("multi-session"), kinds.count("knowledge-update"),
            kinds.count("single-session-user")) == (6, 3, 1)
    rest = sample(items, 5, seed=2, exclude=[q["question_id"] for q in first])
    assert not {q["question_id"] for q in rest} & {q["question_id"] for q in first}


def test_the_pipeline_never_sees_which_sessions_hold_the_answer() -> None:
    visible, truth = split(_item("q1_abs", "multi-session"), "lme-001")
    text = visible.model_dump_json()
    assert "has_answer" not in text and "answer_1" not in text and "q1_abs" not in text
    assert [s.session_id for s in visible.sessions] == ["lme-001-s01", "lme-001-s02",
                                                        "lme-001-s03"]
    assert [s.date.day for s in visible.sessions] == [1, 20, 25]  # sorted by date
    # The benchmark repeats ids within a history: every session still gets its own id.
    assert truth.answer_session_ids == ["lme-001-s02", "lme-001-s03"]
    assert truth.session_ids["lme-001-s01"] == "sharegpt_x"
    assert truth.answer == "3" and truth.abstention


def test_dates_are_read_as_the_benchmark_writes_them() -> None:
    assert parse_date("2023/05/30 (Tue) 23:40") == datetime(2023, 5, 30, 23, 40)


class Scripted:
    """A session extractor that returns fixed operations and records what it saw."""

    def __init__(self, plans: list[list[SessionOperation]]) -> None:
        self.plans = plans
        self.seen: list[tuple[str, int]] = []

    async def extract(self, session: Session, memories: list) -> SessionExtraction:
        self.seen.append((session.session_id, len(memories)))
        return SessionExtraction(self.plans.pop(0))


def _op(action: str, topic: str = "", value: str = "", statement: str = "",
        memory_id: int | None = None) -> SessionOperation:
    return SessionOperation(action=action, memory_id=memory_id, topic=topic, value=value,
                            statement=statement)


def test_facts_are_split_into_topic_and_sentence() -> None:
    from drivemem.longmem.extract import FactChange, SessionFacts, split_fact, to_operations
    assert split_fact("playlists: The user has 20 playlists.") == (
        "playlists", "The user has 20 playlists.")
    assert split_fact("The user has a cat.") == ("fact", "The user has a cat.")
    ops = to_operations(SessionFacts(facts=["job: The user is a nurse."], changed=[
        FactChange(memory_id=3, fact="job: The user is a doctor now.")], forget=[]))
    assert [(o.action, o.memory_id, o.topic, o.value) for o in ops] == [
        ("add", None, "job", "The user is a nurse."),
        ("update", 3, "job", "The user is a doctor now.")]


def _session(sid: str, day: int) -> Session:
    return Session(session_id=sid, date=datetime(2023, 5, day, 9),
                   turns=[Turn(role="user", content="...")])


async def test_sessions_keep_events_other_people_and_old_versions(store) -> None:
    memory = store.driver("lme-001")
    extractor = Scripted([
        [_op("add", "trip", "Rome", "On 2023-05-01 the user flew to Rome."),
         _op("add", "sister", "Anna", "The user's sister Anna loves jazz."),
         _op("add", "job", "teacher", "The user works as a teacher.")],
        [_op("add", "trip", "Oslo", "On 2023-05-10 the user went to Oslo."),  # same topic
         _op("update", "job", "nurse", "The user now works as a nurse.", memory_id=3),
         _op("update", "pets", "cat", "The user has a cat.", memory_id=2),  # wrong topic
         _op("update", "job", "x", "x", memory_id=9),  # no such number
         _op("add", "trip", "Rome", "again")],  # repeats a current memory
        [_op("delete", memory_id=2)],
    ])
    stats = await replay_sessions(memory, [_session("s3", 20), _session("s1", 1),
                                           _session("s2", 10)], extractor)
    assert [sid for sid, _ in extractor.seen] == ["s1", "s2", "s3"]  # oldest first
    current = sorted((m.topic, m.value) for m in await memory.active())
    assert current == [("job", "nurse"), ("pets", "cat"), ("trip", "Oslo"), ("trip", "Rome")]
    everything = await memory.everything()
    assert ("job", "teacher") in {(m.topic, m.value) for m in everything if m.valid_to}
    assert "sister" not in {m.topic for m in everything}  # deleted on request
    assert (stats.added, stats.updated, stats.redirected, stats.rejected, stats.skipped,
            stats.deleted) == (5, 1, 1, 1, 1, 1)


def test_memories_and_histories_are_shown_oldest_first_with_old_versions_marked() -> None:
    from drivemem.memory.store import MemoryRecord
    old = MemoryRecord(id=1, driver_id="q", lineage_id="a", topic="job", value="teacher",
                       statement="The user is a teacher.", source="chat",
                       valid_from=datetime(2023, 1, 1), valid_to=datetime(2023, 3, 1),
                       evidence=[])
    new = old.model_copy(update={"id": 2, "value": "nurse", "statement": "Now a nurse.",
                                 "valid_from": datetime(2023, 3, 1), "valid_to": None})
    text = memory_text([new, old])
    assert text.index("teacher") < text.index("nurse")
    assert "(no longer true since 2023-03-01)" in text and text.count("no longer") == 1
    history = history_text([_session("b", 9), _session("a", 2)])
    assert history.index("2023-05-02") < history.index("2023-05-09")


def test_the_judge_uses_the_benchmark_prompt_for_each_question_type() -> None:
    plain = judge_prompt("multi-session", "Q?", "A", "R", abstention=False)
    assert plain == TEMPLATES["plain"].format("Q?", "A", "R")
    assert "off-by-one" in judge_prompt("temporal-reasoning", "Q", "A", "R", False)
    assert "updated answer" in judge_prompt("knowledge-update", "Q", "A", "R", False)
    assert "Rubric: A" in judge_prompt("single-session-preference", "Q", "A", "R", False)
    assert "unanswerable" in judge_prompt("temporal-reasoning", "Q", "A", "R", True)
    assert is_yes("Yes.") and is_yes("yes") and not is_yes("No")


def test_only_the_judges_final_text_counts_not_its_reasoning() -> None:
    reasoning = [{"type": "reasoning_content", "reasoning_content": {"text": "yes? no, no."}},
                 {"type": "text", "text": "no"}]
    assert reply_text(reasoning) == "no" and not is_yes(reply_text(reasoning))
    assert reply_text(" Yes. ") == "Yes."


class Flaky:
    """A structured chain that fails, returns nothing readable, then answers."""

    def __init__(self, replies: list[Any]) -> None:
        self.replies = replies

    async def ainvoke(self, _messages: list) -> dict[str, Any]:
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        from langchain_core.messages import AIMessage
        raw = AIMessage("", usage_metadata={"input_tokens": 10, "output_tokens": 2,
                                            "total_tokens": 12})
        return {"raw": raw, "parsed": reply, "parsing_error": None if reply else "bad"}


async def test_an_unreadable_reply_is_asked_for_again_and_every_call_is_counted() -> None:
    from drivemem.longmem.extract import SessionExtractor, SessionFacts
    extractor = SessionExtractor.__new__(SessionExtractor)
    answer = SessionFacts(facts=["trip: The user went to Rome."], changed=[], forget=[2])
    extractor._chain = Flaky([RuntimeError("invalid sequence"), None, answer])
    result = await extractor.extract(_session("s1", 1), [])
    assert result.error is None
    assert [(o.action, o.topic, o.statement, o.memory_id) for o in result.operations] == [
        ("add", "trip", "The user went to Rome.", None), ("delete", "", "", 2)]
    assert result.usage.calls == 3 and result.usage.input_tokens == 20
    extractor._chain = Flaky([RuntimeError("a"), RuntimeError("b"), RuntimeError("c")])
    failed = await extractor.extract(_session("s1", 1), [])
    assert failed.operations == [] and failed.usage.calls == 3 and "c" in failed.error


def test_messages_are_labelled_so_each_fact_can_name_its_message() -> None:
    from drivemem.longmem.extract import render_request
    session = Session(session_id="s", date=datetime(2023, 5, 20, 9), turns=[
        Turn(role="user", content="I have 20 playlists."), Turn(role="assistant", content="Ok."),
        Turn(role="user", content="On Spotify.")])
    text = render_request(session, [])
    assert "[U1] user: I have 20 playlists." in text and "[A1] assistant: Ok." in text
    assert "[U2] user: On Spotify." in text and "(none)" in text


def test_assistant_messages_keep_their_first_line_and_list_item_heads() -> None:
    from drivemem.longmem.extract import shorten_assistant
    text = ("Here are some games:\n\nLong explanation that buries everything else.\n"
            "1. Stick Game - played with markers " + "x" * 200 + "\n- **Hoop Dance** - hoops")
    short = shorten_assistant(text)
    assert short.startswith("Here are some games: / 1. Stick Game")
    assert "**Hoop Dance**" in short and "Long explanation" not in short
    assert len(short) < 300 and short.endswith(" ...")
    assert shorten_assistant("") == "" and shorten_assistant("Sure.") == "Sure."
