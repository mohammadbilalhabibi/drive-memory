"""Record, or check, exactly which code the final measurement ran.

    python scripts/freeze.py --write   before the test-driver runs
    python scripts/freeze.py --check   later, e.g. on the commit that gets the freeze tag
    add --longmem to do the same for the LongMemEval mode before its main runs

Writes eval/results/freeze_stage7.json: a SHA-256 of every file of the driver pipeline and
of the evaluation scripts that make the final numbers, the git commit they started from, and
all prompt versions. The LongMemEval mode (src/drivemem/longmem) is apart: it does not change
the driver pipeline, and it has its own file, eval/results/freeze_longmem.json.
"""

import argparse
import hashlib
import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RESULTS = ROOT / "eval" / "results"
SCRIPTS = ["run_route_eval.py", "run_write_eval.py", "run_answer_eval.py", "run_agent_eval.py"]
LONGMEM_SCRIPTS = ["prepare_longmem.py", "run_longmem_eval.py", "judge_longmem.py",
                   "longmem_manifest.json"]


def _files(longmem: bool = False) -> list[Path]:
    code = [p for p in (ROOT / "src" / "drivemem").rglob("*")
            if p.is_file() and p.suffix in (".py", ".json") and "__pycache__" not in p.parts
            and ("longmem" in p.parts) == longmem]
    names = LONGMEM_SCRIPTS if longmem else SCRIPTS
    return sorted(code + [ROOT / "eval" / name for name in names])


def _hashes(longmem: bool = False) -> dict[str, str]:
    return {p.relative_to(ROOT).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in _files(longmem)}


def _versions(longmem: bool = False) -> dict[str, str]:
    sys.path.insert(0, str(ROOT / "src"))
    if longmem:
        from drivemem.longmem.answer import PROMPT_VERSION as lme_answer
        from drivemem.longmem.extract import PROMPT_VERSION as lme_write
        return {"longmem_write": lme_write, "longmem_answer": lme_answer}
    from drivemem.agents.assistant import PROMPT_VERSION as assistant
    from drivemem.agents.planner import PROMPT_VERSION as planner
    from drivemem.agents.scope import PROMPT_VERSION as scope
    from drivemem.assistant.answer import PROMPT_VERSION as answer
    from drivemem.assistant.router import PROMPT_VERSION as router
    from drivemem.memory.extractor import PROMPT_VERSION as write
    return {"router": router, "write": write, "answer": answer, "assistant": assistant,
            "planner": planner, "scope": scope}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--write", action="store_true")
    action.add_argument("--check", action="store_true")
    parser.add_argument("--longmem", action="store_true", help="the LongMemEval mode")
    args = parser.parse_args()
    out = RESULTS / ("freeze_longmem.json" if args.longmem else "freeze_stage7.json")
    if args.write:
        head = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT,
                              capture_output=True, text=True, check=True).stdout.strip()
        out.write_text(json.dumps({
            "date": datetime.now(UTC).isoformat(timespec="seconds"), "started_from": head,
            "prompt_versions": _versions(args.longmem), "files": _hashes(args.longmem)},
            indent=1) + "\n", encoding="utf-8")
        print(f"wrote {out.name}: {len(_files(args.longmem))} files")
        return
    frozen = json.loads(out.read_text("utf-8"))
    now = _hashes(args.longmem)
    changed = sorted(f for f in frozen["files"].keys() | now.keys()
                     if frozen["files"].get(f) != now.get(f))
    if changed:
        raise SystemExit("changed since the freeze: " + ", ".join(changed))
    print(f"unchanged since the freeze: {len(now)} files; prompts {frozen['prompt_versions']}")


if __name__ == "__main__":
    main()
