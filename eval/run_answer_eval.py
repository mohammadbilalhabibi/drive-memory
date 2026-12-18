"""Ask every simulated question to four systems and score the answers.

    python eval/run_answer_eval.py --name v1 --write-run v4
    python eval/run_answer_eval.py --name smoke --write-run v4 --drivers 2

Systems (same model, same prompt, only the context differs):
  memory          memories written by the write path (store of write run <write-run>)
  memory_oracle   perfect memories built from the hidden truth: shows answering errors alone
  full_history    every raw event of the driver in the prompt (baseline)
  no_memory       nothing about the driver (baseline)

The test drivers are only for the final measurement and need --final.
"""

import argparse
import asyncio
import json
import math
import time
from collections import defaultdict
from datetime import UTC, datetime

from drivemem.assistant.answer import PROMPT_VERSION, Assistant, Reply
from drivemem.assistant.context import Context, empty_context, history_context, memory_context
from drivemem.config import PROJECT_ROOT, get_settings
from drivemem.llm import Usage, check_llm_settings, make_llm
from drivemem.memory.store import MemoryStore
from drivemem.memory.writer import replay
from drivemem.schema import Event
from drivemem.scoring import AnswerScore, score_answer, summarise_answers
from drivemem.sim.generate import END
from drivemem.sim.models import Driver, Fact, Question
from drivemem.sim.oracle import Oracle

SIM = PROJECT_ROOT / "data" / "sim"
RUNS = PROJECT_ROOT / "data" / "runs"
RESULTS = PROJECT_ROOT / "eval" / "results"
SYSTEMS = ("memory", "memory_oracle", "full_history", "no_memory")


def _load(path, model):  # noqa: ANN001, ANN202 - tiny helper
    return [model.model_validate_json(x) for x in path.read_text("utf-8").splitlines() if x]


def _percentile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, math.ceil(q * len(ordered)) - 1)], 3)


async def _store_contexts(url: str, drivers: list[str]) -> dict[str, Context]:
    store = MemoryStore(url)
    try:
        return {d: memory_context(await store.driver(d).everything()) for d in drivers}
    finally:
        await store.close()


async def _oracle_contexts(split: str, drivers: list[str], events: dict[str, list[Event]],
                           facts: dict[str, list[Fact]]) -> dict[str, Context]:
    db = RUNS / f"oracle_{split}.sqlite"
    db.unlink(missing_ok=True)
    store = MemoryStore(f"sqlite+aiosqlite:///{db.as_posix()}")
    await store.create_tables()
    for d in drivers:
        driver = Driver(driver_id=d, name="", split=split, events=events[d], facts=facts[d])
        await replay(store.driver(d), events[d], Oracle(driver), END)
    await store.close()
    return await _store_contexts(f"sqlite+aiosqlite:///{db.as_posix()}", drivers)


async def run(args: argparse.Namespace) -> dict:
    """Build the contexts, ask all questions, score and return the result document."""
    settings = get_settings()
    check_llm_settings(settings)
    events: dict[str, list[Event]] = defaultdict(list)
    for e in _load(SIM / "visible" / "events.jsonl", Event):
        if e.driver_id.startswith(f"{args.split}-"):
            events[e.driver_id].append(e)
    drivers = sorted(events)[: args.drivers or None]
    facts: dict[str, list[Fact]] = defaultdict(list)
    for f in _load(SIM / "truth" / "facts.jsonl", Fact):
        facts[f.driver_id].append(f)
    questions = [q for q in _load(SIM / "truth" / "questions.jsonl", Question)
                 if q.driver_id in set(drivers)]

    write_db = RUNS / f"write_{args.split}_{args.write_run}.sqlite"
    write_result = RESULTS / f"write_{args.split}_{args.write_run}.json"
    if not write_db.exists() or not write_result.exists():
        raise SystemExit(f"run first: python eval/run_write_eval.py --name {args.write_run}")
    write_info = json.loads(write_result.read_text("utf-8"))

    contexts: dict[str, dict[str, Context]] = {
        "memory": await _store_contexts(f"sqlite+aiosqlite:///{write_db.as_posix()}", drivers),
        "memory_oracle": await _oracle_contexts(args.split, drivers, events, facts),
        "full_history": {d: history_context(events[d]) for d in drivers},
        "no_memory": {d: empty_context() for d in drivers},
    }
    systems = [s for s in SYSTEMS if s in args.systems.split(",")]
    assistant = Assistant(make_llm(settings, args.rpm))
    limit = asyncio.Semaphore(args.concurrency)

    async def ask(system: str, q: Question) -> Reply:
        async with limit:
            return await assistant.ask(q.text, contexts[system][q.driver_id], q.asked_at)

    started = time.perf_counter()
    replies = await asyncio.gather(*(ask(s, q) for s in systems for q in questions))
    wall = time.perf_counter() - started

    output: dict = {"systems": {}, "failures": {}, "answers": []}
    for i, system in enumerate(systems):
        mine = replies[i * len(questions):(i + 1) * len(questions)]
        scores: list[AnswerScore] = [
            score_answer(q, r.answer, contexts[system][q.driver_id])
            for q, r in zip(questions, mine, strict=True)]
        usage = sum((r.usage for r in mine), Usage())
        cost = usage.cost_usd(settings)
        output["systems"][system] = {
            "metrics": summarise_answers(questions, scores),
            "llm": {
                "calls": usage.calls, "input_tokens": usage.input_tokens,
                "cached_input_tokens": usage.cached_input_tokens,
                "output_tokens": usage.output_tokens,
                "input_tokens_per_question": round(usage.input_tokens / len(questions), 1),
                "cost_usd": round(cost, 5),
                "cost_per_question_usd": round(cost / len(questions), 7),
                "latency_p50_s": _percentile([r.latency_s for r in mine], 0.5),
                "latency_p95_s": _percentile([r.latency_s for r in mine], 0.95),
                "errors": sum(r.error is not None for r in mine),
            },
        }
        rows = [
            {"system": system, "question_id": q.question_id, "kind": q.kind, "question": q.text,
             "expected": q.expected, "answer": r.answer.answer if r.answer else r.error,
             "values": r.answer.values if r.answer else [],
             "known": r.answer.known if r.answer else None,
             "used": r.answer.used if r.answer else [], "correct": s.correct,
             "missing": s.missing, "wrong": s.wrong, "leaked": s.leaked}
            for q, r, s in zip(questions, mine, scores, strict=True)]
        output["answers"] += rows
        failed = [x for x in rows if not x["correct"]]
        output["failures"][system] = failed if system != "no_memory" else failed[:20]

    manifest = json.loads((PROJECT_ROOT / "eval" / "dataset_manifest.json").read_text("utf-8"))
    write_cost = write_info["llm"]["cost_usd"] / max(write_info["run"]["drivers"], 1)
    output["run"] = {
        "name": args.name, "split": args.split, "drivers": len(drivers),
        "questions": len(questions), "model": settings.llm_model,
        "prompt_version": PROMPT_VERSION, "write_run": args.write_run,
        "write_prompt_version": write_info["run"]["prompt_version"],
        "write_cost_per_driver_usd": round(write_cost, 5),
        "events_sha256": manifest["sha256"]["visible/events.jsonl"],
        "date": datetime.now(UTC).isoformat(timespec="seconds"),
        "concurrency": args.concurrency, "rpm": args.rpm, "wall_time_s": round(wall, 1),
    }
    return output


def main() -> None:
    """Command line entry point."""
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--name", required=True, help="Run name, used in the result file name.")
    parser.add_argument("--write-run", required=True, help="Name of the write run to answer from.")
    parser.add_argument("--split", choices=["dev", "test"], default="dev")
    parser.add_argument("--drivers", type=int, default=0, help="Only the first N drivers.")
    parser.add_argument("--systems", default=",".join(SYSTEMS))
    parser.add_argument("--concurrency", type=int, default=12)
    parser.add_argument("--rpm", type=float, default=0,
                        help="Most model calls per minute (0: no limit), e.g. 18 on Bedrock.")
    parser.add_argument("--final", action="store_true", help="Required for the test split.")
    args = parser.parse_args()
    if args.split == "test" and not args.final:
        parser.error("the test split is for the final measurement only: add --final")

    result = asyncio.run(run(args))
    RESULTS.mkdir(parents=True, exist_ok=True)
    # Every answer, so anyone can read what the assistant really said.
    answers = RESULTS / f"answer_{args.split}_{args.name}_answers.jsonl"
    answers.write_text("".join(json.dumps(a, ensure_ascii=False) + "\n"
                               for a in result.pop("answers")), encoding="utf-8", newline="\n")
    result = {"run": result["run"], "systems": result["systems"], "failures": result["failures"]}
    out = RESULTS / f"answer_{args.split}_{args.name}.json"
    out.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8",
                   newline="\n")
    for system, data in result["systems"].items():
        m, llm = data["metrics"], data["llm"]
        print(f"{system:14s} correct {m['correct']['rate']}  answerable "
              f"{m['answerable_correct']['rate']}  refusals {m['correct_refusals']['rate']}  "
              f"leaks {m['leaks']}  tokens/q {llm['input_tokens_per_question']}  "
              f"cost ${llm['cost_usd']}  p50 {llm['latency_p50_s']}s  errors {llm['errors']}")
    print(f"saved {out.relative_to(PROJECT_ROOT)}")


if __name__ == "__main__":
    main()
