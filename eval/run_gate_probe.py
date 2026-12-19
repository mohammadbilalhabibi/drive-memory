"""Does the write path invent memories for messages that state no fact?

    python eval/run_gate_probe.py --name gate_probe --rpm 18

The suggestion buttons of the web page send questions and requests ("What do you know about
me?", "Set up the car the way I like it.", "Plan my drive to Munich ..."). The simulated
drivers never send these, so the write evaluation does not cover them. This probe sends each
one several times, with a new driver's memories and with the example driver's, and counts
runs that add or update a memory (should be none). Four messages that do state facts are the
check that real facts still get through (should change every run).
"""

import argparse
import asyncio
import json
from datetime import UTC, datetime

from drivemem.api.guests import copy_template, load_templates
from drivemem.config import PROJECT_ROOT, get_settings
from drivemem.llm import Usage, check_llm_settings, make_llm
from drivemem.memory.extractor import PROMPT_VERSION, LLMExtractor
from drivemem.memory.store import MemoryRecord

RESULTS = PROJECT_ROOT / "eval" / "results"
NOW = datetime(2026, 12, 19, 10, 0)
NO_FACT = ["What do you know about me?", "Set up the car the way I like it.",
           "Plan my drive to Munich on Saturday with a lunch break, then start the navigation."]


def _memory(i: int, topic: str, value: str) -> MemoryRecord:
    return MemoryRecord(id=i, driver_id="probe", lineage_id=f"l{i}", topic=topic, value=value,
                        statement=f"The driver's {topic} is {value}.", source="chat",
                        valid_from=NOW, valid_to=None, evidence=[])


def cases() -> list[tuple[str, str, list[MemoryRecord], bool]]:
    """(message, which memories, the memories, should something be added or updated)."""
    new = [_memory(1, "cabin temperature preference", "20 degrees"),
           _memory(2, "diet", "vegetarian"), _memory(3, "favourite cuisine", "Italian"),
           _memory(4, "route preference", "scenic routes")]
    template = next(t for t in load_templates() if t.driver == "dev-000")
    _, records = copy_template(template, "probe")
    example = [r.model_copy(update={"id": i})
               for i, r in enumerate((r for r in records if r.valid_to is None), 1)]
    return ([(t, "new driver", new, False) for t in NO_FACT]
            + [("What do you know about me?", "no memories", [], False)]
            + [(t, "example driver", example, False) for t in NO_FACT]
            + [("I like the cabin at 22 degrees.", "no memories", [], True),
               ("I'm vegetarian and I love Italian food.", "new driver", new[:1], True),
               ("Actually, make it 20 degrees from now on.", "one memory",
                [_memory(1, "cabin temperature preference", "22 degrees")], True),
               ("I'm vegan now. Plan my drive to Munich on Saturday.", "new driver", new, True)])


async def run(args: argparse.Namespace) -> dict:
    """Send every case `runs` times and count the runs that changed memories."""
    settings = get_settings()
    check_llm_settings(settings)
    extractor = LLMExtractor(make_llm(settings, args.rpm))
    usage, rows = Usage(), []
    for text, memories_name, memories, wanted in cases():
        runs = args.runs if not wanted else max(3, args.runs // 2)
        changed, proposed, errors = 0, set(), 0
        for _ in range(runs):
            result = await extractor.extract(text, NOW, memories)
            usage += result.usage
            errors += result.error is not None
            ops = {f"{o.action} {o.topic} = {o.value}" for o in result.operations
                   if o.action in ("add", "update")}
            changed += bool(ops)
            proposed |= ops
        rows.append({"message": text, "memories": memories_name, "should_change": wanted,
                     "runs": runs, "runs_that_changed": changed, "errors": errors,
                     "proposed": sorted(proposed)})
        print(f"[{'should change' if wanted else 'no fact'}] {text[:50]!r} ({memories_name}): "
              f"changed in {changed}/{runs}")
    no_fact = [r for r in rows if not r["should_change"]]
    facts = [r for r in rows if r["should_change"]]
    return {
        "run": {"name": args.name, "model": settings.llm_model, "prompt_version": PROMPT_VERSION,
                "rpm": args.rpm, "finished": datetime.now(UTC).isoformat(timespec="seconds")},
        "no_fact": {"runs": sum(r["runs"] for r in no_fact),
                    "runs_that_changed": sum(r["runs_that_changed"] for r in no_fact)},
        "facts": {"runs": sum(r["runs"] for r in facts),
                  "runs_that_changed": sum(r["runs_that_changed"] for r in facts)},
        "llm": {"calls": usage.calls, "cost_usd": round(usage.cost_usd(settings), 5)},
        "cases": rows,
    }


def main() -> None:
    """Command line entry point."""
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--name", required=True)
    parser.add_argument("--runs", type=int, default=10)
    parser.add_argument("--rpm", type=float, default=0, help="model calls per minute (0: no limit)")
    args = parser.parse_args()
    report = asyncio.run(run(args))
    RESULTS.mkdir(parents=True, exist_ok=True)
    path = RESULTS / f"{args.name}.json"
    path.write_text(json.dumps(report, indent=2) + "\n", "utf-8")
    print(f"no fact: {report['no_fact']['runs_that_changed']}/{report['no_fact']['runs']} runs "
          f"changed memories; facts: {report['facts']['runs_that_changed']}/"
          f"{report['facts']['runs']}; ${report['llm']['cost_usd']} -> {path}")


if __name__ == "__main__":
    main()
