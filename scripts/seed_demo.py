"""Create the demo account from one simulated development driver (no LLM calls).

    python scripts/seed_demo.py            # uses DEMO_USERNAME, DEMO_PASSWORD, DEMO_DRIVER
    python scripts/seed_demo.py --reset    # delete the demo driver's data first

Copies the driver's 8 weeks of events and the memories that write run <write-run> learned
from them into the app database (DATABASE_URL). Only development drivers are allowed: the
test drivers are kept for the final measurement.
"""

import argparse
import asyncio
from datetime import UTC, datetime

from drivemem.api.accounts import Accounts
from drivemem.config import PROJECT_ROOT, get_settings
from drivemem.memory.store import MemoryStore
from drivemem.schema import Event


async def seed(args: argparse.Namespace) -> None:
    """Copy events and memories, then create the account."""
    settings = get_settings()
    driver = settings.demo_driver
    if not driver.startswith("dev-"):
        raise SystemExit("DEMO_DRIVER must be a development driver (dev-...)")
    password = settings.demo_password.get_secret_value()
    if len(password) < 12:
        raise SystemExit("set DEMO_PASSWORD (at least 12 characters) in .env")
    source_db = PROJECT_ROOT / "data" / "runs" / f"write_dev_{args.write_run}.sqlite"
    if not source_db.exists():
        raise SystemExit(f"run first: python eval/run_write_eval.py --name {args.write_run}")
    lines = (PROJECT_ROOT / "data" / "sim" / "visible" / "events.jsonl").read_text("utf-8")
    events = [e for e in (Event.model_validate_json(x) for x in lines.splitlines())
              if e.driver_id == driver]

    source = MemoryStore(f"sqlite+aiosqlite:///{source_db.as_posix()}")
    records = await source.driver(driver).everything()
    await source.close()

    target = MemoryStore(settings.database_url)
    await target.create_tables()
    accounts = Accounts(target.engine)
    await accounts.create_tables()
    memory = target.driver(driver)
    now = datetime.now(UTC).replace(tzinfo=None)
    if args.reset:
        await memory.erase(at=now, requested_by="seed_demo --reset")
        await accounts.remove(driver)
    elif await memory.count_events() or await memory.everything():
        raise SystemExit(f"{driver} already has data; use --reset to replace it")
    await memory.add_events(events)
    await memory.import_records(records)
    await accounts.add(settings.demo_username, password, driver, now)
    await target.close()
    current = sum(r.valid_to is None for r in records)
    print(f"demo account '{settings.demo_username}' -> {driver}: {len(events)} events, "
          f"{current} current memories, {len(records) - current} old versions")


def main() -> None:
    """Command line entry point."""
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--write-run", default="v4", help="Write run to copy memories from.")
    parser.add_argument("--reset", action="store_true")
    asyncio.run(seed(parser.parse_args()))


if __name__ == "__main__":
    main()
