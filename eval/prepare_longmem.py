"""Pick the LongMemEval questions once, before any model call, and hide their answers.

    python eval/prepare_longmem.py

Reads the two downloaded files in data/longmemeval/ and writes, for the main set (100
questions) and a separate tuning set (20 questions, used only to tune the prompts):
  data/longmemeval/visible/<set>_s.jsonl       question, date and the S history (about 48 sessions)
  data/longmemeval/visible/<set>_oracle.jsonl  the same question with only the answer sessions
  data/longmemeval/truth/<set>.jsonl           answers, question types, original ids (judge only)
and eval/longmem_manifest.json. Both sets are in proportion to the six question types, with a
fixed seed. Existing files are never overwritten, so the sample stays the one first drawn.
"""

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path

from drivemem.config import PROJECT_ROOT
from drivemem.longmem.data import load_release, sample, split, write_jsonl

DATA = PROJECT_ROOT / "data" / "longmemeval"
FILES = {"s": "longmemeval_s_cleaned.json", "oracle": "longmemeval_oracle.json"}
SETS = {"main": (100, 2026, "lme-{:03d}"), "tune": (20, 2027, "tune-{:02d}")}
MANIFEST = PROJECT_ROOT / "eval" / "longmem_manifest.json"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def main() -> None:
    argparse.ArgumentParser(description=__doc__.splitlines()[0]).parse_args()
    outputs = [DATA / "visible" / f"{name}_{h}.jsonl" for name in SETS for h in FILES]
    outputs += [DATA / "truth" / f"{name}.jsonl" for name in SETS]
    if any(p.exists() for p in outputs):
        raise SystemExit("the sample exists already; it is never drawn again")
    releases = {h: load_release(DATA / f) for h, f in FILES.items()}
    oracle = {q["question_id"]: q for q in releases["oracle"]}
    manifest: dict = {"source": "huggingface.co/datasets/xiaowu0162/longmemeval-cleaned (MIT)",
                      "files": {f: _sha256(DATA / f) for f in FILES.values()}, "sets": {}}
    taken: list[str] = []
    for name, (n, seed, pattern) in SETS.items():
        picked = sample(releases["s"], n, seed, exclude=taken)
        taken += [q["question_id"] for q in picked]
        rows = {h: [] for h in FILES}
        truths = []
        for i, item in enumerate(picked, 1):
            qid = pattern.format(i)
            other = oracle[item["question_id"]]
            assert other["question"] == item["question"], item["question_id"]
            visible, truth = split(item, qid)
            rows["s"].append(visible)
            rows["oracle"].append(split(other, qid)[0])
            truths.append(truth)
        for h, items in rows.items():
            write_jsonl(DATA / "visible" / f"{name}_{h}.jsonl", items)
        write_jsonl(DATA / "truth" / f"{name}.jsonl", truths)
        manifest["sets"][name] = {
            "questions": n, "seed": seed,
            "question_types": dict(sorted(Counter(t.question_type for t in truths).items())),
            "abstention": sum(t.abstention for t in truths),
            "sessions_s": sum(len(q.sessions) for q in rows["s"]),
            "sessions_oracle": sum(len(q.sessions) for q in rows["oracle"]),
            "questions_with_a_session_after_the_question": sum(
                any(s.date > q.asked_at for s in q.sessions) for q in rows["s"]),
            "question_ids": [t.question_id for t in truths],
        }
    MANIFEST.write_text(json.dumps(manifest, indent=1) + "\n", encoding="utf-8")
    for name, info in manifest["sets"].items():
        print(name, {k: v for k, v in info.items() if k != "question_ids"})


if __name__ == "__main__":
    main()
