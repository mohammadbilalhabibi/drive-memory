"""Write the demo driver templates for guest sessions (src/drivemem/api/demo_drivers.json).

    python scripts/export_demo_drivers.py                 # dev-000, memories of write run v4
    python scripts/export_demo_drivers.py --drivers dev-000 dev-003 --write-run v4

A template is one simulated development driver: the events it may see (data/sim/visible) and
the memories that write run <write-run> learned from them. Never hidden truth, never test
drivers. The file is committed so the server needs neither data/ nor model calls to start.
"""

import argparse
import asyncio
import json

from drivemem.api.guests import TEMPLATES, Template, TemplateMemory
from drivemem.config import PROJECT_ROOT
from drivemem.memory.store import MemoryStore
from drivemem.schema import Event


async def export(args: argparse.Namespace) -> None:
    """Read events and memories, write the template file."""
    if not all(d.startswith("dev-") for d in args.drivers):
        raise SystemExit("only development drivers (dev-...) can be demo templates")
    source_db = PROJECT_ROOT / "data" / "runs" / f"write_dev_{args.write_run}.sqlite"
    if not source_db.exists():
        raise SystemExit(f"run first: python eval/run_write_eval.py --name {args.write_run}")
    lines = (PROJECT_ROOT / "data" / "sim" / "visible" / "events.jsonl").read_text("utf-8")
    events = [Event.model_validate_json(x) for x in lines.splitlines()]

    source = MemoryStore(f"sqlite+aiosqlite:///{source_db.as_posix()}")
    templates = []
    for driver in args.drivers:
        records = await source.driver(driver).everything()
        templates.append(Template(
            driver=driver,
            events=[e for e in events if e.driver_id == driver],
            memories=[TemplateMemory.model_validate(r, from_attributes=True) for r in records]))
    await source.close()

    data = {"write_run": args.write_run,
            "drivers": [t.model_dump(mode="json") for t in templates]}
    TEMPLATES.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8",
                         newline="\n")
    for t in templates:
        current = sum(m.valid_to is None for m in t.memories)
        print(f"{t.driver}: {len(t.events)} events, {current} current memories, "
              f"{len(t.memories) - current} old versions")
    print(f"wrote {TEMPLATES.name} ({TEMPLATES.stat().st_size // 1024} KB)")


def main() -> None:
    """Command line entry point."""
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--drivers", nargs="+", default=["dev-000"])
    parser.add_argument("--write-run", default="v4", help="Write run to copy memories from.")
    asyncio.run(export(parser.parse_args()))


if __name__ == "__main__":
    main()
