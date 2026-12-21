"""Short load test of the live demo: only the page and the health check, no model calls.

    python eval/run_live_load.py --url https://18-197-196-24.sslip.io --name live

For each level (1, then 3 users at once) every user asks for the page and the health check in
turn, one request after the other, for --seconds. Writes eval/results/load_<name>.json with
requests per second, p50/p95 times and errors. Kept low on purpose: it is a shared server.
"""

import argparse
import asyncio
import json
import statistics
import time
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

import httpx

RESULTS = Path(__file__).resolve().parents[1] / "eval" / "results"
PATHS = ("/", "/api/health")


def _percentile(values: list[float], share: float) -> float:
    """Nearest-rank percentile in milliseconds."""
    ordered = sorted(values)
    return round(1000 * ordered[max(0, round(share * len(ordered)) - 1)], 1)


async def _level(client: httpx.AsyncClient, users: int, seconds: float) -> dict:
    """`users` users at once, each sending requests one after the other for `seconds`."""
    times: dict[str, list[float]] = {p: [] for p in PATHS}
    errors: Counter[str] = Counter()
    end = time.perf_counter() + seconds

    async def user(start: int) -> None:
        sent = start
        while time.perf_counter() < end:
            path = PATHS[sent % len(PATHS)]
            sent += 1
            began = time.perf_counter()
            try:
                response = await client.get(path)
                ok = response.status_code == 200 and (
                    path != "/api/health" or response.json().get("status") == "ok")
                if not ok:
                    errors[f"{path} {response.status_code}"] += 1
                    continue
            except httpx.HTTPError as error:
                errors[f"{path} {type(error).__name__}"] += 1
                continue
            times[path].append(time.perf_counter() - began)

    started = time.perf_counter()
    await asyncio.gather(*(user(i) for i in range(users)))
    elapsed = time.perf_counter() - started
    done = sum(len(v) for v in times.values())
    return {"users": users, "seconds": round(elapsed, 1), "ok": done,
            "errors": dict(errors), "requests_per_s": round(done / elapsed, 2),
            "by_path": {p: {"n": len(v), "p50_ms": _percentile(v, 0.5),
                            "p95_ms": _percentile(v, 0.95),
                            "mean_ms": round(1000 * statistics.fmean(v), 1)}
                        for p, v in times.items() if v}}


async def run(url: str, levels: list[int], seconds: float) -> list[dict]:
    """All levels, one after the other, on one connection pool."""
    async with httpx.AsyncClient(base_url=url, timeout=10.0) as client:
        await client.get("/api/health")  # opens the connection, so TLS is not in the first time
        return [await _level(client, users, seconds) for users in levels]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", required=True)
    parser.add_argument("--name", required=True)
    parser.add_argument("--users", type=int, nargs="+", default=[1, 3])
    parser.add_argument("--seconds", type=float, default=30.0, help="per level")
    args = parser.parse_args()
    levels = asyncio.run(run(args.url.rstrip("/"), args.users, args.seconds))
    path = RESULTS / f"load_{args.name}.json"
    path.write_text(json.dumps({
        "date": datetime.now(UTC).isoformat(timespec="seconds"), "url": args.url,
        "paths": list(PATHS),
        "note": "measured from the author's laptop over the internet; times include the network",
        "levels": levels}, indent=1) + "\n", encoding="utf-8")
    for level in levels:
        print(level)
    print(f"wrote {path.name}")


if __name__ == "__main__":
    main()
