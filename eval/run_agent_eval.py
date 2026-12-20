"""Give the assistant agent real tasks: set up the car, and plan trips through the planner agent.

    python eval/run_agent_eval.py --name v1 --write-run v4
    python eval/run_agent_eval.py --name smoke --write-run v4 --drivers 2

The assistant works from the memories of write run <write-run>. It controls a simulated car
over MCP and asks a separate trip-planning agent over A2A (JSON-RPC over HTTP, in-process). The
planner looks up places over its own MCP server. Every trip is run under three sharing
policies, which decide what reaches the planner:

  select   the memories the assistant chose (by number); code sends them, but never old
           versions or memories learned from car sensors or the calendar
  all      every current memory, including sensor and calendar ones (baseline)
  none     nothing (baseline)

Before the tool loop, a check reads only the request and leaves out the comfort tools when it
asks only for a trip (drivemem.agents.scope); --no-scope runs without it, as before.

Scoring uses the car's recorded tool calls, the data sent to the planner and the plan's ids,
checked against the hidden truth. The test drivers are only for the final measurement.
"""

import argparse
import asyncio
import json
import logging
import math
import time
from collections import defaultdict
from datetime import UTC, datetime
from typing import Any

import httpx
from mcp import Client

from drivemem.agents.assistant import PROMPT_VERSION as ASSISTANT_VERSION
from drivemem.agents.assistant import AssistantRun, PlannerClient, run_assistant
from drivemem.agents.planner import PROMPT_VERSION as PLANNER_VERSION
from drivemem.agents.planner import build_planner_app
from drivemem.agents.scope import PROMPT_VERSION as SCOPE_VERSION
from drivemem.agents.scope import ScopeGate
from drivemem.car.vehicle import COMFORT_TOOLS, CarState, make_car_server
from drivemem.config import PROJECT_ROOT, get_settings
from drivemem.llm import Stopwatch, Usage, check_llm_settings, make_llm
from drivemem.memory.store import MemoryRecord, MemoryStore
from drivemem.scoring import rate
from drivemem.sim.models import Driver, Fact
from drivemem.sim.tasks import Task, make_tasks
from drivemem.task_scoring import score_comfort, score_trip, summarise_comfort, summarise_trips

SIM = PROJECT_ROOT / "data" / "sim"
RUNS = PROJECT_ROOT / "data" / "runs"
RESULTS = PROJECT_ROOT / "eval" / "results"
POLICIES = ("select", "all", "none")
PLANNER_URL = "http://planner.local"


def _percentile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, math.ceil(q * len(ordered)) - 1)], 3)


async def _memories(url: str, drivers: list[str]) -> dict[str, list[MemoryRecord]]:
    store = MemoryStore(url)
    try:
        return {d: await store.driver(d).everything() for d in drivers}
    finally:
        await store.close()


def _llm_block(runs: list[tuple[AssistantRun, float]], settings: Any) -> dict:
    assistant = sum((r.usage for r, _ in runs), Usage())  # the check and the tool loop
    planner = sum((r.planner_usage for r, _ in runs), Usage())
    total = assistant + planner
    n = len(runs)
    return {
        "tasks": n, "assistant_calls": assistant.calls, "planner_calls": planner.calls,
        "input_tokens": total.input_tokens, "cached_input_tokens": total.cached_input_tokens,
        "output_tokens": total.output_tokens,
        "cost_usd": round(total.cost_usd(settings), 5),
        "cost_per_task_usd": round(total.cost_usd(settings) / n, 6) if n else None,
        "planner_share_of_cost": round(planner.cost_usd(settings) / total.cost_usd(settings), 3)
        if total.input_tokens else None,
        "latency_p50_s": _percentile([s for _, s in runs], 0.5),
        "latency_p95_s": _percentile([s for _, s in runs], 0.95),
        "errors": sum(r.loop.error is not None for r, _ in runs),
    }


def _unoffered(run: AssistantRun) -> list[str]:
    """Tools the model called although the loop was not given them (or that do not exist)."""
    return [name for name, _ in run.loop.tool_calls if name not in run.offered]


def _removed_comfort_calls(run: AssistantRun) -> list[str]:
    """Calls to comfort tools the check had taken away (they never reach the car)."""
    return [name for name in _unoffered(run) if name in COMFORT_TOOLS]


def _scope_block(runs: list[AssistantRun], settings: Any) -> dict:
    """How often the check took the comfort tools away, what the model tried anyway, and what
    the check itself cost (it is also included in the llm block's totals)."""
    checked = [r for r in runs if r.scope is not None]
    tried = [_removed_comfort_calls(r) for r in runs]
    usage = sum((r.scope.usage for r in checked), Usage())
    return {
        "checked": len(checked),
        "comfort_tools_removed": rate(sum(r.scope.only_trip for r in checked), len(checked)),
        "runs_calling_a_removed_comfort_tool": rate(sum(bool(t) for t in tried), len(runs)),
        "removed_comfort_tool_calls": sum(len(t) for t in tried),
        "other_unoffered_calls": sum(len(_unoffered(r)) for r in runs) - sum(map(len, tried)),
        "errors": sum(r.scope.error is not None for r in checked),
        "llm": {"calls": usage.calls, "input_tokens": usage.input_tokens,
                "output_tokens": usage.output_tokens,
                "cost_usd": round(usage.cost_usd(settings), 5),
                "latency_p50_s": _percentile([r.scope.latency_s for r in checked], 0.5),
                "latency_p95_s": _percentile([r.scope.latency_s for r in checked], 0.95)},
    }


def _row(task: Task, policy: str, run: AssistantRun, seconds: float, car: CarState,
         score: dict) -> dict:
    trip = run.trips[-1] if run.trips else None
    check = run.scope
    return {
        "task_id": task.task_id, "kind": task.kind, "policy": policy, "request": task.text,
        "truth": task.model_dump(include={"temperature", "drive_mode", "music", "destination",
                                          "route", "amenity", "cuisine", "diet", "needed_keys"},
                                 exclude_none=True),
        "tool_calls": run.loop.tool_calls, "car_actions": car.actions,
        "sent_to_planner": [m.statement for m in trip.shared] if trip else None,
        "refused_numbers": trip.refused if trip else None,
        "replaced_numbers": trip.replaced if trip else None,
        "blocked_numbers": trip.blocked if trip else None,
        "refused_by_subject": [m.statement for m in trip.not_fitting] if trip else None,
        "planner_reply": trip.reply if trip else None,
        "scope": check.scope.model_dump() if check and check.scope else None,
        "scope_error": check.error if check else None,
        "comfort_tools_offered": sorted(COMFORT_TOOLS & set(run.offered)),
        "unoffered_calls": _unoffered(run),
        "final_text": run.loop.final_text, "error": run.loop.error,
        "seconds": round(seconds, 2), "score": score,
    }


async def run(args: argparse.Namespace) -> dict:
    """Run every task, score it and return the result document."""
    settings = get_settings()
    check_llm_settings(settings)
    facts: dict[str, list[Fact]] = defaultdict(list)
    for line in (SIM / "truth" / "facts.jsonl").read_text("utf-8").splitlines():
        f = Fact.model_validate_json(line)
        if f.driver_id.startswith(f"{args.split}-"):
            facts[f.driver_id].append(f)
    drivers = sorted(facts)[: args.drivers or None]
    write_db = RUNS / f"write_{args.split}_{args.write_run}.sqlite"
    if not write_db.exists():
        raise SystemExit(f"run first: python eval/run_write_eval.py --name {args.write_run}")
    memories = await _memories(f"sqlite+aiosqlite:///{write_db.as_posix()}", drivers)
    tasks = [t for d in drivers for t in make_tasks(
        Driver(driver_id=d, name="", split=args.split, events=[], facts=facts[d]))]
    policies = [p for p in POLICIES if p in args.policies.split(",")]
    jobs = [(t, "select") for t in tasks if t.kind == "comfort"]
    jobs += [(t, p) for p in policies for t in tasks if t.kind == "trip"]

    llm = make_llm(settings, args.rpm)  # one model, one pace, for assistant and planner
    scope = None if args.no_scope else ScopeGate(llm)
    app = build_planner_app(llm, PLANNER_URL)
    limit = asyncio.Semaphore(args.concurrency)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=PLANNER_URL,
                                 timeout=settings.llm_timeout * 4) as http:
        planner = PlannerClient(http, PLANNER_URL)

        async def one(task: Task, policy: str) -> tuple[AssistantRun, float, CarState]:
            async with limit:
                car = CarState()
                with Stopwatch() as clock:  # leaves out waiting for --rpm
                    async with Client(make_car_server(car)) as car_client:
                        result = await run_assistant(llm, task.text, task.asked_at,
                                                     memories[task.driver_id], car_client,
                                                     planner, policy, scope=scope)
                return result, clock.seconds(), car

        started = time.perf_counter()
        done = await asyncio.gather(*(one(t, p) for t, p in jobs))
        wall = time.perf_counter() - started

    output: dict[str, Any] = {"comfort": {}, "trips": {}, "failures": [], "rows": []}
    groups: dict[str, list] = defaultdict(list)
    for (task, policy), (result, seconds, car) in zip(jobs, done, strict=True):
        if task.kind == "comfort":
            score, group = score_comfort(task, car.actions), "comfort"
        else:
            score = score_trip(task, result.trips, car.actions, facts[task.driver_id])
            group = policy
        groups[group].append((score, result, seconds))
        row = _row(task, policy, result, seconds, car, score)
        output["rows"].append(row)
        if not score["success"] and (group in ("comfort", "select")):
            output["failures"].append(row)

    if groups["comfort"]:
        output["comfort"] = {
            "metrics": summarise_comfort([s for s, _, _ in groups["comfort"]]),
            "llm": _llm_block([(r, t) for _, r, t in groups["comfort"]], settings),
            "scope": _scope_block([r for _, r, _ in groups["comfort"]], settings)}
    for policy in policies:
        output["trips"][policy] = {
            "metrics": summarise_trips([s for s, _, _ in groups[policy]]),
            "llm": _llm_block([(r, t) for _, r, t in groups[policy]], settings),
            "scope": _scope_block([r for _, r, _ in groups[policy]], settings)}

    output["run"] = {
        "name": args.name, "split": args.split, "drivers": len(drivers), "tasks": len(tasks),
        "runs": len(jobs), "model": settings.llm_model, "write_run": args.write_run,
        "assistant_prompt_version": ASSISTANT_VERSION,
        "planner_prompt_version": PLANNER_VERSION,
        "scope_prompt_version": None if args.no_scope else SCOPE_VERSION,
        "date": datetime.now(UTC).isoformat(timespec="seconds"),
        "concurrency": args.concurrency, "rpm": args.rpm, "wall_time_s": round(wall, 1),
    }
    return output


def _scope_text(block: dict) -> str:
    removed, tried = block["comfort_tools_removed"], block["runs_calling_a_removed_comfort_tool"]
    return (f"comfort tools removed {removed['k']}/{removed['n']}  "
            f"still called one {tried['k']}/{tried['n']}  check errors {block['errors']}")


def main() -> None:
    """Command line entry point."""
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--name", required=True, help="Run name, used in the result file name.")
    parser.add_argument("--write-run", required=True, help="Write run whose memories are used.")
    parser.add_argument("--split", choices=["dev", "test"], default="dev")
    parser.add_argument("--drivers", type=int, default=0, help="Only the first N drivers.")
    parser.add_argument("--policies", default=",".join(POLICIES))
    parser.add_argument("--concurrency", type=int, default=8)
    parser.add_argument("--rpm", type=float, default=0,
                        help="Most model calls per minute (0: no limit), e.g. 18 on Bedrock.")
    parser.add_argument("--no-scope", action="store_true",
                        help="No check before the tool loop: every tool, as before.")
    parser.add_argument("--final", action="store_true", help="Required for the test split.")
    args = parser.parse_args()
    if args.split == "test" and not args.final:
        parser.error("the test split is for the final measurement only: add --final")

    logging.disable(logging.INFO)  # libraries log one line per HTTP request; keep the output short
    result = asyncio.run(run(args))
    RESULTS.mkdir(parents=True, exist_ok=True)
    rows = RESULTS / f"agent_{args.split}_{args.name}_runs.jsonl"
    rows.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in result.pop("rows")),
                    encoding="utf-8", newline="\n")
    ordered = {k: result[k] for k in ("run", "comfort", "trips", "failures")}
    out = RESULTS / f"agent_{args.split}_{args.name}.json"
    out.write_text(json.dumps(ordered, indent=2, ensure_ascii=False) + "\n", encoding="utf-8",
                   newline="\n")
    if ordered["comfort"]:
        m, llm = ordered["comfort"]["metrics"], ordered["comfort"]["llm"]
        print(f"comfort   success {m['success']['rate']}  temp {m['temperature_ok']['rate']}  "
              f"mode {m['drive_mode_ok']['rate']}  music {m['music_ok']['rate']}  "
              f"unrequested {m['unrequested_actions']['rate']}  "
              f"cost ${llm['cost_usd']}  p50 {llm['latency_p50_s']}s  errors {llm['errors']}  "
              f"{_scope_text(ordered['comfort']['scope'])}")
    for policy, data in ordered["trips"].items():
        m, llm = data["metrics"], data["llm"]
        print(f"trip/{policy:6s} success {m['success']['rate']}  plan {m['plan_ok']['rate']}  "
              f"needed shared {m['needed_preferences_shared']['rate']}  "
              f"over-shared {m['tasks_sharing_unneeded_memories']['rate']}  "
              f"partner {m['personal_details_shared']}  "
              f"unrequested {m['unrequested_actions']['rate']}  cost ${llm['cost_usd']}  "
              f"p50 {llm['latency_p50_s']}s  errors {llm['errors']}  "
              f"{_scope_text(data['scope'])}")
    print(f"saved {out.relative_to(PROJECT_ROOT)}")


if __name__ == "__main__":
    main()
