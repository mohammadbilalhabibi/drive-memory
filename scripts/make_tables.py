"""Write the README results tables from eval/results/*.json (never by hand).

    python scripts/make_tables.py          # update README.md
    python scripts/make_tables.py --check  # fail if README.md is out of date
"""

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
README = ROOT / "README.md"
RESULTS = ROOT / "eval" / "results"
SYSTEM_NAMES = {
    "memory": "Memory (this project)",
    "memory_oracle": "Perfect memory (from the truth)",
    "full_history": "Full history in the prompt",
    "no_memory": "No memory",
}


def _pct(x: dict) -> str:
    return f"{x['rate'] * 100:.1f}% ({x['k']}/{x['n']})"


def _load(pattern: str) -> list[dict]:
    return [json.loads(p.read_text("utf-8")) for p in sorted(RESULTS.glob(pattern))]


MODEL_NAMES = {
    "eu.amazon.nova-micro-v1:0": "Nova Micro",
    "eu.amazon.nova-lite-v1:0": "Nova Lite",
    "eu.amazon.nova-2-lite-v1:0": "Nova 2 Lite",
}


def _model(r: dict) -> str:
    """Short model name for a result file."""
    model = r["run"].get("model", "?")
    return MODEL_NAMES.get(model, model)


def write_table() -> str:
    """One row per dev run of the write path, in name order (v1, v2, ...)."""
    rows = [
        "| Run | Model | Current facts found | Learned by day 14 | Stale facts | Old versions kept "
        "| Deleted facts still stored | False memories | Precision | Cost (20 drivers) "
        "| Latency p50 / p95 |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in _load("write_dev_*.json"):
        m, llm = r["metrics"], r["llm"]
        rows.append(
            f"| {r['run']['name']} | {_model(r)} | {_pct(m['current_facts_found'])} "
            f"| {_pct(m['chat_facts_learned_by_day_14'])} | {_pct(m['stale_facts'])} "
            f"| {_pct(m['old_versions_kept'])} | {_pct(m['deleted_facts_still_stored'])} "
            f"| {m['active_memories'].get('false', 0)} | {_pct(m['precision'])} "
            f"| ${llm['cost_usd']:.3f} "
            f"| {llm['latency_p50_s']:.2f} s / {llm['latency_p95_s']:.2f} s |"
        )
    return "\n".join(rows)


def answer_table() -> str:
    """One row per dev run and system of the answer evaluation."""
    rows = [
        "| Run | Model | System | Correct | Answerable correct | Correct refusals "
        "| Leaked: deleted / never stated / other driver | Input tokens per question "
        "| Cost per 1,000 questions | Latency p50 / p95 |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in _load("answer_dev_*.json"):
        for system, data in r["systems"].items():
            m, llm, leaks = data["metrics"], data["llm"], data["metrics"]["leaks"]
            rows.append(
                f"| {r['run']['name']} | {_model(r)} | {SYSTEM_NAMES.get(system, system)} "
                f"| {_pct(m['correct'])} | {_pct(m['answerable_correct'])} "
                f"| {_pct(m['correct_refusals'])} "
                f"| {leaks['deleted']} / {leaks['never_stated']} / {leaks['other_driver']} "
                f"| {llm['input_tokens_per_question']:,.0f} "
                f"| ${llm['cost_per_question_usd'] * 1000:.3f} "
                f"| {llm['latency_p50_s']:.2f} s / {llm['latency_p95_s']:.2f} s |"
            )
    return "\n".join(rows)


def kind_table() -> str:
    """Share of correct answers per question type, for the newest dev run."""
    runs = _load("answer_dev_*.json")
    if not runs:
        return "(no answer results yet)"
    r = runs[-1]
    systems = list(r["systems"])
    kinds = list(next(iter(r["systems"].values()))["metrics"]["by_kind"])
    rows = [
        f"Run `{r['run']['name']}`:",
        "",
        "| Question type | " + " | ".join(SYSTEM_NAMES.get(s, s) for s in systems) + " |",
        "|---|" + "---|" * len(systems),
    ]
    for kind in kinds:
        cells = []
        for s in systems:
            x = r["systems"][s]["metrics"]["by_kind"][kind]
            cells.append(f"{x['rate'] * 100:.0f}% ({x['k']}/{x['n']})")
        rows.append(f"| {kind} | " + " | ".join(cells) + " |")
    return "\n".join(rows)


POLICY_NAMES = {
    "select": "Assistant chooses (this project)",
    "all": "Share every memory",
    "none": "Share nothing",
}


def _ms(llm: dict) -> str:
    return f"{llm['latency_p50_s']:.1f} s / {llm['latency_p95_s']:.1f} s"


def agent_policy_table() -> str:
    """Trips under each sharing policy, for the newest dev agent run."""
    runs = _load("agent_dev_*.json")
    if not runs:
        return "(no agent results yet)"
    r = runs[-1]
    rows = [
        f"Run `{r['run']['name']}`, {r['trips']['select']['metrics']['success']['n']} trips:",
        "",
        "| What reaches the planner | Trip done right (plan + navigation) "
        "| Needed preferences sent | Trips with unneeded memories sent | Partner's name sent "
        "| Memories sent per trip | Cost per trip | Latency p50 / p95 |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for policy, data in r["trips"].items():
        m, llm = data["metrics"], data["llm"]
        rows.append(
            f"| {POLICY_NAMES.get(policy, policy)} | {_pct(m['success'])} "
            f"| {_pct(m['needed_preferences_shared'])} "
            f"| {_pct(m['tasks_sharing_unneeded_memories'])} "
            f"| {m['personal_details_shared']} times | {m['memories_shared_per_trip']} "
            f"| ${llm['cost_per_task_usd']:.4f} | {_ms(llm)} |"
        )
    return "\n".join(rows)


def agent_run_table() -> str:
    """One row per dev agent run: car set-up, and trips where the assistant chooses."""
    rows = [
        "| Run | Model | Car set up right | Music invented | Trip done right "
        "| Needed preferences sent "
        "| Trips with unneeded memories sent | Sensor memories stopped by code "
        "| Unrequested car changes on trips | Trips without the comfort tools (check) |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in _load("agent_dev_*.json"):
        c, m = r["comfort"]["metrics"], r["trips"]["select"]["metrics"]
        blocked = m.get("sensor_or_calendar_memories_blocked")
        scope = r["trips"]["select"].get("scope") or {}
        rows.append(
            f"| {r['run']['name']} | {_model(r)} | {_pct(c['success'])} "
            f"| {_pct(c['guessed_music'])} "
            f"| {_pct(m['success'])} | {_pct(m['needed_preferences_shared'])} "
            f"| {_pct(m['tasks_sharing_unneeded_memories'])} "
            f"| {'no guard yet' if blocked is None else blocked} "
            f"| {_pct(m['unrequested_actions'])} "
            f"| {_pct(scope['comfort_tools_removed']) if scope.get('checked') else 'no check'} |"
        )
    return "\n".join(rows)


def route_table() -> str:
    """One row per dev run of the chat router."""
    rows = [
        "| Run | Model | Messages routed right | remember | question | action "
        "| Sent to the agent by mistake | Cost per 1,000 messages | Latency p50 / p95 |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for r in _load("route_dev_*.json"):
        m, llm = r["metrics"], r["llm"]
        per = m["per_route"]
        cells = " | ".join(f"{per[x]['k']}/{per[x]['n']}"
                           for x in ("remember", "question", "action"))
        rows.append(
            f"| {r['run']['name']} | {_model(r)} | {_pct(m['correct'])} | {cells} "
            f"| {m['sent_to_agent_by_mistake']} | ${llm['cost_per_message_usd'] * 1000:.3f} "
            f"| {_ms(llm)} |"
        )
    return "\n".join(rows)


TABLES = {"write": write_table, "answer": answer_table, "answer_kinds": kind_table,
          "agent_policies": agent_policy_table, "agent_runs": agent_run_table,
          "route": route_table}


def render(text: str) -> str:
    """README text with every table between its markers replaced."""
    for name, build in TABLES.items():
        start, end = f"<!-- TABLE:{name} -->", f"<!-- /TABLE:{name} -->"
        pattern = re.compile(re.escape(start) + r".*?" + re.escape(end), re.DOTALL)
        if not pattern.search(text):
            raise SystemExit(f"markers {start} ... {end} not found in README.md")
        table = build()
        text = pattern.sub(lambda _, t=table, s=start, e=end: f"{s}\n{t}\n{e}", text)
    return text


if __name__ == "__main__":
    current = README.read_text("utf-8")
    updated = render(current)
    if "--check" in sys.argv:
        sys.exit(0 if updated == current else "README.md tables are out of date")
    README.write_text(updated, encoding="utf-8", newline="\n")
    print("README.md updated")
