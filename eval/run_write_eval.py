"""Replay simulated drivers through the write path and score the memory store against the truth.

    python eval/run_write_eval.py --name v1               # all 20 dev drivers
    python eval/run_write_eval.py --name smoke --drivers 2

The test drivers are only for the final measurement and need --final.
"""

import argparse
import asyncio
import json
import math
import time
from collections import defaultdict
from datetime import UTC, datetime, timedelta

from drivemem.config import PROJECT_ROOT, get_settings
from drivemem.llm import check_llm_settings, make_llm
from drivemem.memory.extractor import PROMPT_VERSION, LLMExtractor
from drivemem.memory.store import MemoryRecord, MemoryStore
from drivemem.memory.writer import WriteStats, replay
from drivemem.schema import Event
from drivemem.scoring import known_at, rate, score_driver, summarise
from drivemem.sim.generate import END, START
from drivemem.sim.models import Fact

SIM = PROJECT_ROOT / "data" / "sim"
RESULTS = PROJECT_ROOT / "eval" / "results"
# Every driver has stated their preferences by day 14 and changed none of them yet.
CHECKPOINT = START + timedelta(days=14)


def _load(path, model):  # noqa: ANN001, ANN202 - tiny helper
    return [model.model_validate_json(x) for x in path.read_text("utf-8").splitlines() if x]


def _percentile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, math.ceil(q * len(ordered)) - 1)], 3)


async def run(args: argparse.Namespace) -> dict:
    """Replay, score and return the result document."""
    settings = get_settings()
    check_llm_settings(settings)
    events: dict[str, list[Event]] = defaultdict(list)
    for e in _load(SIM / "visible" / "events.jsonl", Event):
        if e.driver_id.startswith(f"{args.split}-"):
            events[e.driver_id].append(e)
    drivers = sorted(events)[: args.drivers or None]

    db = PROJECT_ROOT / "data" / "runs" / f"write_{args.split}_{args.name}.sqlite"
    db.parent.mkdir(parents=True, exist_ok=True)
    db.unlink(missing_ok=True)
    store = MemoryStore(f"sqlite+aiosqlite:///{db.as_posix()}")
    await store.create_tables()
    extractor = LLMExtractor(make_llm(settings, args.rpm))
    limit = asyncio.Semaphore(args.concurrency)

    snapshots: dict[str, list[MemoryRecord]] = {}

    async def one(driver_id: str) -> WriteStats:
        memory = store.driver(driver_id)

        async def snapshot(_: datetime) -> None:
            snapshots[driver_id] = await memory.active()

        async with limit:
            return await replay(memory, events[driver_id], extractor, END, [CHECKPOINT], snapshot)

    started = time.perf_counter()
    stats = WriteStats()
    for s in await asyncio.gather(*(one(d) for d in drivers)):
        stats.merge(s)
    wall = time.perf_counter() - started

    facts: dict[str, list[Fact]] = defaultdict(list)
    for f in _load(SIM / "truth" / "facts.jsonl", Fact):
        facts[f.driver_id].append(f)
    scores = [score_driver(d, facts[d], await store.driver(d).everything()) for d in drivers]
    early = [x for d in drivers for x in known_at(facts[d], snapshots.get(d, []), CHECKPOINT)]
    await store.close()

    said = {e.event_id: e.payload["text"] for d in drivers for e in events[d] if e.kind == "chat"}

    def fact_row(f: Fact) -> dict:
        return {"driver": f.driver_id, "key": f.key, "value": f.value, "source": f.source,
                "said": [said[i] for i in f.evidence if i in said][:1]}

    def memory_row(m: MemoryRecord) -> dict:
        return {"driver": m.driver_id, "topic": m.topic, "value": m.value,
                "said": [said[i] for i in m.evidence if i in said][:1]}

    manifest = json.loads((PROJECT_ROOT / "eval" / "dataset_manifest.json").read_text("utf-8"))
    cost = stats.usage.cost_usd(settings)
    return {
        "run": {
            "name": args.name, "split": args.split, "drivers": len(drivers),
            "model": settings.llm_model, "prompt_version": PROMPT_VERSION,
            "events_sha256": manifest["sha256"]["visible/events.jsonl"],
            "date": datetime.now(UTC).isoformat(timespec="seconds"),
            "concurrency": args.concurrency, "rpm": args.rpm, "wall_time_s": round(wall, 1),
        },
        "metrics": summarise(scores) | {
            "chat_facts_learned_by_day_14": rate(sum(ok for _, ok in early), len(early))},
        "write_operations": {k: getattr(stats, k) for k in (
            "chat_events", "added", "updated", "deleted", "skipped", "rejected", "filtered",
            "redirected", "merged", "errors")},
        "llm": {
            "calls": stats.usage.calls, "input_tokens": stats.usage.input_tokens,
            "cached_input_tokens": stats.usage.cached_input_tokens,
            "output_tokens": stats.usage.output_tokens, "cost_usd": round(cost, 5),
            "cost_per_chat_message_usd": round(cost / max(stats.chat_events, 1), 7),
            "latency_p50_s": _percentile(stats.latencies_s, 0.5),
            "latency_p95_s": _percentile(stats.latencies_s, 0.95),
            "prices_per_million": [settings.llm_price_input_per_m,
                                   settings.llm_price_cached_input_per_m,
                                   settings.llm_price_output_per_m],
        },
        "failures": {
            "missed_current_facts": [fact_row(f) for s in scores for f, ok in s.current if not ok],
            "not_learned_by_day_14": [fact_row(f) for f, ok in early if not ok],
            "stale_facts": [fact_row(f) for s in scores for f in s.stale],
            "old_versions_lost": [fact_row(f) for s in scores for f, ok in s.history if not ok],
            "deleted_but_stored": [fact_row(f) for s in scores for f in s.deletion_failures],
            "false_memories": [memory_row(m) for s in scores for m in s.memories.get("false", [])],
            "other_memories": [memory_row(m) for s in scores for m in s.memories.get("other", [])],
            "llm_errors": stats.error_messages[:20],
            # Not failures by themselves: what the code-enforced rules refused to store.
            "filtered_operations": [
                f"{x}  <- {said.get(x.split(' ')[0], '')!r}" for x in stats.filtered_examples],
        },
    }


def main() -> None:
    """Command line entry point."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--name", required=True, help="Run name, used in the result file name.")
    parser.add_argument("--split", choices=["dev", "test"], default="dev")
    parser.add_argument("--drivers", type=int, default=0, help="Only the first N drivers.")
    parser.add_argument("--concurrency", type=int, default=8)
    parser.add_argument("--rpm", type=float, default=0,
                        help="Most model calls per minute (0: no limit), e.g. 18 on Bedrock.")
    parser.add_argument("--final", action="store_true", help="Required for the test split.")
    args = parser.parse_args()
    if args.split == "test" and not args.final:
        parser.error("the test split is for the final measurement only: add --final")

    result = asyncio.run(run(args))
    RESULTS.mkdir(parents=True, exist_ok=True)
    out = RESULTS / f"write_{args.split}_{args.name}.json"
    out.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8",
                   newline="\n")
    m, llm = result["metrics"], result["llm"]
    print(json.dumps({"metrics": m, "write_operations": result["write_operations"], "llm": llm},
                     indent=2, ensure_ascii=False))
    print({k: len(v) for k, v in result["failures"].items()})
    print(f"saved {out.relative_to(PROJECT_ROOT)}")


if __name__ == "__main__":
    main()
