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


def _pct(x: dict) -> str:
    return f"{x['rate'] * 100:.1f}% ({x['k']}/{x['n']})"


def write_table() -> str:
    """One row per dev run of the write path, in name order (v1, v2, ...)."""
    rows = [
        "| Run | Current facts found | Learned by day 14 | Stale facts | Old versions kept "
        "| Deleted facts still stored | False memories | Precision | Cost (20 drivers) "
        "| Latency p50 / p95 |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for path in sorted(RESULTS.glob("write_dev_*.json")):
        r = json.loads(path.read_text("utf-8"))
        m, llm = r["metrics"], r["llm"]
        rows.append(
            f"| {r['run']['name']} | {_pct(m['current_facts_found'])} "
            f"| {_pct(m['chat_facts_learned_by_day_14'])} | {_pct(m['stale_facts'])} "
            f"| {_pct(m['old_versions_kept'])} | {_pct(m['deleted_facts_still_stored'])} "
            f"| {m['active_memories'].get('false', 0)} | {_pct(m['precision'])} "
            f"| ${llm['cost_usd']:.3f} "
            f"| {llm['latency_p50_s']:.2f} s / {llm['latency_p95_s']:.2f} s |"
        )
    return "\n".join(rows)


def render(text: str) -> str:
    """README text with the table between its markers replaced."""
    start, end = "<!-- TABLE:write -->", "<!-- /TABLE:write -->"
    pattern = re.compile(re.escape(start) + r".*?" + re.escape(end), re.DOTALL)
    if not pattern.search(text):
        raise SystemExit(f"markers {start} ... {end} not found in README.md")
    return pattern.sub(lambda _: f"{start}\n{write_table()}\n{end}", text)


if __name__ == "__main__":
    current = README.read_text("utf-8")
    updated = render(current)
    if "--check" in sys.argv:
        sys.exit(0 if updated == current else "README.md tables are out of date")
    README.write_text(updated, encoding="utf-8", newline="\n")
    print("README.md updated")
