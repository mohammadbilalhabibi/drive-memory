"""Measure the chat router: does each message reach the right replier?

    python eval/run_route_eval.py --name v1

Messages of the split, each distinct text once:
  remember  preference statements and changes, "forget my ...", other people's preferences
  question  the simulated questions about the driver, general small-talk questions
  action    one-time wishes, the agent tasks of stage 4, car and drive small talk

Labels come from the templates the simulator wrote the messages with (sim/catalog.py), never
from the model. The test split is for the final measurement only.
"""

import argparse
import asyncio
import json
import math
from collections import Counter, defaultdict
from datetime import UTC, datetime

from drivemem.assistant.router import PROMPT_VERSION, Router, Routing
from drivemem.car.maps import DESTINATIONS
from drivemem.config import PROJECT_ROOT, get_settings
from drivemem.llm import Usage, check_llm_settings, make_llm
from drivemem.schema import Event
from drivemem.sim import catalog as cat
from drivemem.sim.models import Question
from drivemem.sim.tasks import COMFORT, TRIP

SIM = PROJECT_ROOT / "data" / "sim"
RESULTS = PROJECT_ROOT / "eval" / "results"
INTENTS = ("remember", "question", "action")


def template_labels(split: str) -> dict[str, str]:
    """Every chat text the simulator can write for the split, with its route."""
    labels: dict[str, str] = {}
    for pref in cat.PREFERENCES:
        for v in pref.values:
            for template in (*pref.state[split], *pref.change[split]):
                labels[template.format(v=v)] = "remember"
            labels[cat.HEARSAY[pref.key][split].format(v=v)] = "remember"
            if pref.key in cat.ONE_TIME:
                labels[cat.ONE_TIME[pref.key][split].format(v=v)] = "action"
        labels[cat.FORGET[split].format(label=pref.label)] = "remember"
    for text in cat.SMALL_TALK[split]:
        labels[text] = cat.SMALL_TALK_ROUTE[text]
    return labels


def messages(split: str) -> list[tuple[str, str, str]]:
    """(text, expected route, where it comes from), each distinct text once."""
    labels = template_labels(split)
    out: dict[str, tuple[str, str]] = {}
    for line in (SIM / "visible" / "events.jsonl").read_text("utf-8").splitlines():
        event = Event.model_validate_json(line)
        if event.kind == "chat" and event.driver_id.startswith(f"{split}-"):
            text = str(event.payload["text"])
            if text not in labels:
                raise SystemExit(f"no label for chat text: {text!r}")
            out[text] = (labels[text], "chat event")
    for line in (SIM / "truth" / "questions.jsonl").read_text("utf-8").splitlines():
        q = Question.model_validate_json(line)
        if q.split == split:
            out[q.text] = ("question", f"question ({q.kind})")
    out[COMFORT[split]] = ("action", "agent task")
    for city in DESTINATIONS:
        out[TRIP[split].format(city=city)] = ("action", "agent task")
    return [(text, label, origin) for text, (label, origin) in sorted(out.items())]


def _percentile(values: list[float], q: float) -> float | None:
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, math.ceil(q * len(ordered)) - 1)], 3) \
        if ordered else None


async def run(args: argparse.Namespace) -> dict:
    """Route every message and score it."""
    settings = get_settings()
    check_llm_settings(settings)
    items = messages(args.split)
    router = Router(make_llm(settings, args.rpm))
    limit = asyncio.Semaphore(args.concurrency)

    async def one(text: str) -> Routing:
        async with limit:
            return await router.route(text)

    routed = await asyncio.gather(*(one(text) for text, _, _ in items))
    confusion: dict[str, Counter] = defaultdict(Counter)
    rows, wrong = [], []
    for (text, label, origin), r in zip(items, routed, strict=True):
        got = r.intent or "error"
        confusion[label][got] += 1
        row = {"text": text, "expected": label, "got": got, "from": origin, "error": r.error}
        rows.append(row)
        if got != label:
            wrong.append(row)
    usage = sum((r.usage for r in routed), Usage())
    per_intent = {i: {"k": confusion[i][i], "n": sum(confusion[i].values())} for i in INTENTS}
    correct = sum(v["k"] for v in per_intent.values())
    return {
        "run": {"name": args.name, "split": args.split, "messages": len(items),
                "model": settings.llm_model, "prompt_version": PROMPT_VERSION,
                "concurrency": args.concurrency, "rpm": args.rpm,
                "date": datetime.now(UTC).isoformat(timespec="seconds")},
        "metrics": {
            "correct": {"k": correct, "n": len(items),
                        "rate": round(correct / len(items), 4) if items else None},
            "per_route": per_intent,
            "confusion": {label: dict(c) for label, c in confusion.items()},
            "sent_to_agent_by_mistake": sum(confusion[i]["action"] for i in INTENTS
                                            if i != "action"),
        },
        "llm": {"calls": usage.calls, "input_tokens": usage.input_tokens,
                "output_tokens": usage.output_tokens,
                "cost_usd": round(usage.cost_usd(settings), 5),
                "cost_per_message_usd": round(usage.cost_usd(settings) / len(items), 7),
                "latency_p50_s": _percentile([r.latency_s for r in routed], 0.5),
                "latency_p95_s": _percentile([r.latency_s for r in routed], 0.95),
                "errors": sum(r.intent is None for r in routed)},
        "wrong": wrong,
        "rows": rows,
    }


def main() -> None:
    """Command line entry point."""
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--name", required=True)
    parser.add_argument("--split", choices=["dev", "test"], default="dev")
    parser.add_argument("--concurrency", type=int, default=12)
    parser.add_argument("--rpm", type=float, default=0,
                        help="Most model calls per minute (0: no limit), e.g. 18 on Bedrock.")
    parser.add_argument("--dry-run", action="store_true", help="Only count the messages.")
    parser.add_argument("--final", action="store_true", help="Required for the test split.")
    args = parser.parse_args()
    if args.split == "test" and not args.final:
        parser.error("the test split is for the final measurement only: add --final")
    if args.dry_run:
        items = messages(args.split)
        print(len(items), "messages", Counter((label, origin.split(" (")[0])
                                              for _, label, origin in items))
        return
    result = asyncio.run(run(args))
    rows = result.pop("rows")
    RESULTS.mkdir(parents=True, exist_ok=True)
    (RESULTS / f"route_{args.split}_{args.name}_rows.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8",
        newline="\n")
    out = RESULTS / f"route_{args.split}_{args.name}.json"
    out.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8",
                   newline="\n")
    m, llm = result["metrics"], result["llm"]
    print(f"correct {m['correct']['k']}/{m['correct']['n']}  per route {m['per_route']}  "
          f"to agent by mistake {m['sent_to_agent_by_mistake']}  cost ${llm['cost_usd']}  "
          f"p50 {llm['latency_p50_s']}s  errors {llm['errors']}")
    print(f"saved {out.relative_to(PROJECT_ROOT)}")


if __name__ == "__main__":
    main()
