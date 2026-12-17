"""Generate the simulated drivers into data/sim and record checksums in eval/."""

import json
from pathlib import Path

from drivemem.sim.dataset import write

ROOT = Path(__file__).resolve().parents[1]

if __name__ == "__main__":
    manifest = write(ROOT / "data" / "sim")
    text = json.dumps(manifest, indent=2) + "\n"
    (ROOT / "eval" / "dataset_manifest.json").write_text(text, encoding="utf-8", newline="\n")
    print(text)
