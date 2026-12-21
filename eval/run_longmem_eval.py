"""LongMemEval: write the memories of each chat history, then answer the questions.

    python eval/run_longmem_eval.py write  --set tune --haystack oracle --name v1
    python eval/run_longmem_eval.py answer --set tune --haystack oracle --write-run v1 --name v1
    python eval/run_longmem_eval.py answer --set main --haystack s --system history --name v1
    python eval/run_longmem_eval.py driver --set main --haystack oracle --name v1

Only data/longmemeval/visible is read here; the answers are judged by eval/judge_longmem.py.
  write    replays each history, oldest session first, through the LongMemEval mode of the
           write path (one model call per session). It can be stopped and started again: a
           finished history is skipped, an unfinished one is redone.
  answer   memory: all memories written by run <write-run>; history: every session in the
           prompt (the baseline). Same model and prompt, only the context differs.
  driver   the unchanged driver pipeline (one call per user message, the driver prompts) and
           its answer prompt, to show what the LongMemEval mode adds.
"""

import argparse
import asyncio
import json
import math
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from drivemem.assistant.answer import PROMPT_VERSION as DRIVER_ANSWER_VERSION
from drivemem.assistant.answer import Assistant
from drivemem.assistant.context import memory_context
from drivemem.config import PROJECT_ROOT, Settings, get_settings
from drivemem.llm import Usage, check_llm_settings, make_llm
from drivemem.longmem.answer import PROMPT_VERSION as ANSWER_VERSION
from drivemem.longmem.answer import LmeAnswerer, LmeReply, history_text, memory_text
from drivemem.longmem.data import LmeQuestion, read_questions
from drivemem.longmem.extract import PROMPT_VERSION as WRITE_VERSION
from drivemem.longmem.extract import SessionExtractor, replay_sessions
from drivemem.memory.extractor import PROMPT_VERSION as DRIVER_WRITE_VERSION
from drivemem.memory.extractor import LLMExtractor
from drivemem.memory.store import MemoryStore
from drivemem.memory.writer import WriteStats, replay
from drivemem.schema import Event

VISIBLE = PROJECT_ROOT / "data" / "longmemeval" / "visible"
RUNS = PROJECT_ROOT / "data" / "runs"
RESULTS = PROJECT_ROOT / "eval" / "results"
WRITE_OUTPUT_TOKENS = 3000  # a whole session can hold many facts


def _percentile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, math.ceil(q * len(ordered)) - 1)], 3)


def _questions(args: argparse.Namespace) -> list[LmeQuestion]:
    questions = read_questions(VISIBLE / f"{args.set}_{args.haystack}.jsonl")
    return questions[: args.questions or None]


def _db(args: argparse.Namespace, run: str) -> Path:
    return RUNS / f"lme_{args.set}_{args.haystack}_{run}.sqlite"


def _usage_block(usage: Usage, latencies: list[float], settings: Settings) -> dict[str, Any]:
    return {"calls": usage.calls, "input_tokens": usage.input_tokens,
            "output_tokens": usage.output_tokens,
            "cost_usd": round(usage.cost_usd(settings), 5),
            "latency_p50_s": _percentile(latencies, 0.5),
            "latency_p95_s": _percentile(latencies, 0.95)}


def _save(name: str, document: dict[str, Any]) -> Path:
    RESULTS.mkdir(parents=True, exist_ok=True)
    path = RESULTS / f"{name}.json"
    path.write_text(json.dumps(document, indent=1, ensure_ascii=False, default=str) + "\n",
                    encoding="utf-8")
    return path


def _progress(path: Path) -> dict[str, dict[str, Any]]:
    if not path.exists():
        return {}
    rows = [json.loads(x) for x in path.read_text("utf-8").split("\n") if x]
    return {r["qid"]: r for r in rows}


async def write(args: argparse.Namespace, settings: Settings) -> None:
    """Replay every history through the session extractor."""
    questions = _questions(args)
    db = _db(args, args.name)
    progress_file = db.with_suffix(".progress.jsonl")
    done = _progress(progress_file)
    todo = [q for q in questions if q.qid not in done]
    calls = sum(len(q.sessions) for q in todo)
    if calls > args.max_calls:
        raise SystemExit(f"{calls} model calls planned, more than --max-calls {args.max_calls}")
    print(f"{len(todo)} histories to write ({len(done)} done), {calls} model calls")
    llm = make_llm(settings.model_copy(update={"llm_max_output_tokens": WRITE_OUTPUT_TOKENS}),
                   args.rpm)
    extractor = SessionExtractor(llm)
    store = MemoryStore(f"sqlite+aiosqlite:///{db.as_posix()}")
    await store.create_tables()
    limit = asyncio.Semaphore(args.concurrency)
    started = time.perf_counter()

    async def one(q: LmeQuestion) -> None:
        async with limit:
            memory = store.driver(q.qid)
            await memory.erase(at=datetime.now(UTC).replace(tzinfo=None), requested_by="restart")
            t0 = time.perf_counter()
            stats = await replay_sessions(memory, q.sessions, extractor)
            everything = await memory.everything()
            row = {"qid": q.qid, "sessions": len(q.sessions),
                   "seconds": round(time.perf_counter() - t0, 1), "memories": len(everything),
                   "current": sum(m.valid_to is None for m in everything),
                   **{k: getattr(stats, k) for k in ("added", "updated", "deleted", "skipped",
                                                     "rejected", "redirected", "errors")},
                   "usage": stats.usage.__dict__, "latencies_s": stats.latencies_s,
                   "error_messages": stats.error_messages[:5]}
            with progress_file.open("a", encoding="utf-8") as f:
                f.write(json.dumps(row) + "\n")
            print(f"{q.qid}: {len(q.sessions)} sessions, {row['memories']} memories, "
                  f"{stats.errors} errors, ${stats.usage.cost_usd(settings):.4f}", flush=True)

    try:
        await asyncio.gather(*(one(q) for q in todo))
    finally:
        await store.close()
    rows = [r for r in _progress(progress_file).values() if r["qid"] in {q.qid for q in questions}]
    usage = sum((Usage(**r["usage"]) for r in rows), Usage())
    latencies = [x for r in rows for x in r["latencies_s"]]
    path = _save(f"lme_write_{args.set}_{args.haystack}_{args.name}", {
        "run": {"name": args.name, "set": args.set, "haystack": args.haystack,
                "questions": len(rows), "model": settings.llm_model,
                "write_prompt_version": WRITE_VERSION, "rpm": args.rpm,
                "date": datetime.now(UTC).isoformat(timespec="seconds"),
                "wall_time_s_this_start": round(time.perf_counter() - started, 1)},
        "llm": _usage_block(usage, latencies, settings),
        "sessions": sum(r["sessions"] for r in rows),
        "errors": sum(r["errors"] for r in rows),
        "memories_per_history": {
            "mean": round(sum(r["memories"] for r in rows) / max(len(rows), 1), 1),
            "max": max((r["memories"] for r in rows), default=0)},
        "counts": {k: sum(r[k] for r in rows) for k in ("added", "updated", "deleted", "skipped",
                                                         "rejected", "redirected")},
        "error_examples": [m for r in rows for m in r["error_messages"]][:10],
    })
    print(f"wrote {path.name}: ${usage.cost_usd(settings):.4f}, {usage.calls} calls")


async def _contexts(args: argparse.Namespace, questions: list[LmeQuestion]) -> dict[str, str]:
    if args.system == "history":
        return {q.qid: history_text(q.sessions) for q in questions}
    db = _db(args, args.write_run)
    done = _progress(db.with_suffix(".progress.jsonl"))
    missing = [q.qid for q in questions if q.qid not in done]
    if missing:
        raise SystemExit(f"write run {args.write_run} has not finished {len(missing)} histories")
    store = MemoryStore(f"sqlite+aiosqlite:///{db.as_posix()}")
    try:
        return {q.qid: memory_text(await store.driver(q.qid).everything()) for q in questions}
    finally:
        await store.close()


def _answer_document(args: argparse.Namespace, settings: Settings, system: str,
                     rows: list[dict[str, Any]], replies: list[LmeReply], wall: float,
                     versions: dict[str, str]) -> dict[str, Any]:
    usage = sum((r.usage for r in replies), Usage())
    return {"run": {"name": args.name, "set": args.set, "haystack": args.haystack,
                    "system": system, "questions": len(rows), "model": settings.llm_model,
                    **versions, "rpm": args.rpm, "wall_time_s": round(wall, 1),
                    "date": datetime.now(UTC).isoformat(timespec="seconds")},
            "llm": _usage_block(usage, [r.latency_s for r in replies], settings),
            "input_tokens_per_question": {
                "p50": _percentile([r.usage.input_tokens for r in replies], 0.5),
                "max": max((r.usage.input_tokens for r in replies), default=0)},
            "errors": sum(bool(r.error) for r in replies), "rows": rows}


async def answer(args: argparse.Namespace, settings: Settings) -> None:
    """Answer every question from one kind of context."""
    questions = _questions(args)
    contexts = await _contexts(args, questions)
    answerer = LmeAnswerer(make_llm(settings, args.rpm))
    limit = asyncio.Semaphore(args.concurrency)

    async def one(q: LmeQuestion) -> LmeReply:
        async with limit:
            return await answerer.ask(q.question, contexts[q.qid], q.asked_at)

    started = time.perf_counter()
    replies = await asyncio.gather(*(one(q) for q in questions))
    rows = [{"qid": q.qid, "answer": r.text, "error": r.error,
             "input_tokens": r.usage.input_tokens, "output_tokens": r.usage.output_tokens,
             "seconds": round(r.latency_s, 2)} for q, r in zip(questions, replies, strict=True)]
    versions = {"answer_prompt_version": ANSWER_VERSION}
    if args.system == "memory":
        versions |= {"write_run": args.write_run, "write_prompt_version": WRITE_VERSION}
    name = f"lme_answers_{args.set}_{args.haystack}_{args.system}_{args.name}"
    path = _save(name, _answer_document(args, settings, args.system, rows, replies,
                                        time.perf_counter() - started, versions))
    print(f"wrote {path.name}: {sum(bool(r.error) for r in replies)} errors, "
          f"${sum((r.usage for r in replies), Usage()).cost_usd(settings):.4f}")


def _events(q: LmeQuestion) -> list[Event]:
    """The user's messages as chat events, a second apart within a session."""
    return [Event(event_id=f"{s.session_id}-{i}", driver_id=q.qid,
                  time=s.date + timedelta(seconds=i), kind="chat", payload={"text": t.content})
            for s in q.sessions for i, t in enumerate(s.turns) if t.role == "user"]


async def driver(args: argparse.Namespace, settings: Settings) -> None:
    """The unchanged driver pipeline: its write path and its answer prompt."""
    questions = _questions(args)
    events = {q.qid: _events(q) for q in questions}
    calls = sum(len(e) for e in events.values()) + len(questions)
    if calls > args.max_calls:
        raise SystemExit(f"{calls} model calls planned, more than --max-calls {args.max_calls}")
    llm = make_llm(settings, args.rpm)
    extractor, assistant = LLMExtractor(llm), Assistant(llm)
    store = MemoryStore("sqlite+aiosqlite:///" + _db(args, f"driver_{args.name}").as_posix())
    await store.create_tables()
    limit = asyncio.Semaphore(args.concurrency)

    async def one(q: LmeQuestion) -> tuple[LmeReply, WriteStats]:
        async with limit:
            memory = store.driver(q.qid)
            await memory.erase(at=datetime.now(UTC).replace(tzinfo=None), requested_by="restart")
            # Every session counts, also one dated after the question (as for the other systems).
            end = max([q.asked_at, *(e.time for e in events[q.qid])]) + timedelta(minutes=1)
            stats = await replay(memory, events[q.qid], extractor, end)
            reply = await assistant.ask(q.question, memory_context(await memory.everything()),
                                        q.asked_at)
            text = reply.answer.answer if reply.answer else ""
            return LmeReply(text, reply.usage, reply.latency_s, reply.error), stats

    started = time.perf_counter()
    try:
        done = await asyncio.gather(*(one(q) for q in questions))
    finally:
        await store.close()
    rows = [{"qid": q.qid, "answer": r.text, "error": r.error,
             "input_tokens": r.usage.input_tokens, "output_tokens": r.usage.output_tokens,
             "seconds": round(r.latency_s, 2),
             "messages": len(events[q.qid]), "write_errors": s.errors}
            for q, (r, s) in zip(questions, done, strict=True)]
    write_usage = sum((s.usage for _, s in done), Usage())
    document = _answer_document(args, settings, "driver_pipeline", rows, [r for r, _ in done],
                                time.perf_counter() - started,
                                {"answer_prompt_version": DRIVER_ANSWER_VERSION,
                                 "write_prompt_version": DRIVER_WRITE_VERSION})
    document["write_llm"] = _usage_block(write_usage, [x for _, s in done for x in s.latencies_s],
                                         settings)
    path = _save(f"lme_answers_{args.set}_{args.haystack}_driver_{args.name}", document)
    print(f"wrote {path.name}: write ${write_usage.cost_usd(settings):.4f}, "
          f"answers ${document['llm']['cost_usd']}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=["write", "answer", "driver"])
    parser.add_argument("--set", choices=["main", "tune"], required=True)
    parser.add_argument("--haystack", choices=["s", "oracle"], required=True)
    parser.add_argument("--name", required=True)
    parser.add_argument("--system", choices=["memory", "history"], default="memory")
    parser.add_argument("--write-run", help="for answer --system memory")
    parser.add_argument("--questions", type=int, default=0, help="only the first N")
    parser.add_argument("--concurrency", type=int, default=6)
    parser.add_argument("--rpm", type=float, default=0, help="model calls per minute (0: no pause)")
    parser.add_argument("--max-calls", type=int, default=6000, help="refuse to start above this")
    args = parser.parse_args()
    if args.command == "answer" and args.system == "memory" and not args.write_run:
        parser.error("--write-run is needed for --system memory")
    settings = get_settings()
    check_llm_settings(settings)
    asyncio.run({"write": write, "answer": answer, "driver": driver}[args.command](args, settings))


if __name__ == "__main__":
    main()
