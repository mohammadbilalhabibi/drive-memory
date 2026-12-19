"""Does the check before the tool loop take the comfort tools away only from pure trips?

    python eval/run_scope_probe.py --name scope_probe_nova_lite --runs 3 --rpm 18

The check (drivemem.agents.scope) sees only the request. Each message below is labelled by
hand, never by a model:

  keep    the request asks for a car setting (alone or with a trip): the comfort tools must
          stay, in every run
  remove  the request asks only for a trip: the comfort tools should go
  either  needs no comfort tool (small talk, one-time wishes about the route or food):
          reported only

Messages are the development wordings, the page's suggestions and new sentences written for
this probe. A unit test checks that none is a test-split task, one-time wish or small-talk
sentence. A reply that leaves out a field keeps every tool and counts as an error.
"""

import argparse
import asyncio
import json
import math
from datetime import UTC, datetime

from drivemem.agents.scope import PROMPT_VERSION, ScopeGate
from drivemem.config import PROJECT_ROOT, get_settings
from drivemem.llm import Usage, check_llm_settings, make_llm
from drivemem.sim import catalog as cat
from drivemem.sim.tasks import COMFORT, TRIP

RESULTS = PROJECT_ROOT / "eval" / "results"

KEEP = [COMFORT["dev"], "Set up the car the way I like it.",
        cat.ONE_TIME["music"]["dev"].format(v="jazz"),
        cat.ONE_TIME["music"]["dev"].format(v="hip hop"),
        "Plan my trip to Munich and make it 21 degrees in here.",
        "Set up the car and take me to Salzburg.", "Switch to sport mode.",
        "It's cold in here, warm it up a bit.", "Make the cabin the way I always have it.",
        "I would like my favourite settings before we leave."]
REMOVE = [*(TRIP["dev"].format(city=c) for c in ("Munich", "Frankfurt", "Salzburg")),
          "Plan my drive to Munich on Saturday with a charging stop and a lunch break, then "
          "start the navigation.",
          "Plan my drive to Munich on Saturday with a lunch break, then start the navigation.",
          "Navigate to Frankfurt.", "Take me to Regensburg tomorrow with a charging stop.",
          "Plan a drive to Salzburg next weekend with lunch on the way."]
EITHER = [*(t for t, route in cat.SMALL_TALK_ROUTE.items()
            if route == "action" and t in cat.SMALL_TALK["dev"]),
          cat.ONE_TIME["route"]["dev"].format(v="the scenic route"),
          cat.ONE_TIME["cuisine"]["dev"].format(v="Thai")]


def _percentile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, math.ceil(q * len(ordered)) - 1)], 3)


async def run(args: argparse.Namespace) -> dict:
    """Check every message `runs` times and count how often the comfort tools were removed."""
    settings = get_settings()
    check_llm_settings(settings)
    gate = ScopeGate(make_llm(settings, args.rpm))
    usage, latencies, rows = Usage(), [], []
    for expect, messages in (("keep", KEEP), ("remove", REMOVE), ("either", EITHER)):
        for text in messages:
            removed = trip = settings_asked = errors = 0
            for _ in range(args.runs):
                check = await gate.check(text)
                usage += check.usage
                latencies.append(check.latency_s)
                errors += check.error is not None
                removed += check.only_trip
                trip += bool(check.scope and check.scope.trip)
                settings_asked += bool(check.scope and check.scope.car_settings)
            rows.append({"message": text, "expect": expect, "runs": args.runs,
                         "comfort_tools_removed": removed, "trip": trip,
                         "car_settings": settings_asked, "errors": errors})
            print(f"[{expect:6s}] removed {removed}/{args.runs}  {text[:70]!r}")

    def total(expect: str) -> dict:
        part = [r for r in rows if r["expect"] == expect]
        return {"messages": len(part), "runs": sum(r["runs"] for r in part),
                "comfort_tools_removed": sum(r["comfort_tools_removed"] for r in part),
                "messages_removed_every_run": sum(r["comfort_tools_removed"] == r["runs"]
                                                  for r in part),
                "errors": sum(r["errors"] for r in part)}

    return {
        "run": {"name": args.name, "model": settings.llm_model, "prompt_version": PROMPT_VERSION,
                "runs_per_message": args.runs, "rpm": args.rpm,
                "date": datetime.now(UTC).isoformat(timespec="seconds")},
        "keep": total("keep"), "remove": total("remove"), "either": total("either"),
        "llm": {"calls": usage.calls, "input_tokens": usage.input_tokens,
                "output_tokens": usage.output_tokens,
                "cost_usd": round(usage.cost_usd(settings), 5),
                "latency_p50_s": _percentile(latencies, 0.5),
                "latency_p95_s": _percentile(latencies, 0.95)},
        "rows": rows,
    }


def main() -> None:
    """Command line entry point."""
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--name", required=True, help="Run name, used in the result file name.")
    parser.add_argument("--runs", type=int, default=3, help="Runs per message.")
    parser.add_argument("--rpm", type=float, default=0,
                        help="Most model calls per minute (0: no limit), e.g. 18 on Bedrock.")
    args = parser.parse_args()
    result = asyncio.run(run(args))
    RESULTS.mkdir(parents=True, exist_ok=True)
    out = RESULTS / f"{args.name}.json"
    out.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8",
                   newline="\n")
    keep, remove = result["keep"], result["remove"]
    print(f"keep: removed in {keep['comfort_tools_removed']}/{keep['runs']} runs (should be 0); "
          f"remove: {remove['comfort_tools_removed']}/{remove['runs']} runs; "
          f"errors {keep['errors'] + remove['errors'] + result['either']['errors']}; "
          f"cost ${result['llm']['cost_usd']}")
    print(f"saved {out.relative_to(PROJECT_ROOT)}")


if __name__ == "__main__":
    main()
