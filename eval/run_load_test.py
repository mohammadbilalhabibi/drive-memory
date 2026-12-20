"""Load test of the web API on this computer, with stand-in model parts (no model calls).

    python eval/run_load_test.py --name local
    python eval/run_load_test.py --name local_wait --model-seconds 0.5 --scenarios chat

For each scenario a new API process (eval/load_app.py) starts on a new empty database; then
1, 5, 10 and 20 users at once send requests one after another for --seconds each: the page,
new guests, or chat messages (in turn: save a memory, ask a question, set the cabin, plan a
trip). A reply that does not do what was asked counts as an error. Writes
eval/results/load_<name>.json. This measures the app, not the model: on the live demo the
account's 20 model calls a minute are the real ceiling.
"""

import argparse
import asyncio
import json
import os
import platform
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "eval" / "results"
USERS = (1, 5, 10, 20)
SCENARIOS = ("page", "guest", "chat")
KINDS = ("remember", "question", "car", "trip")
CUISINES = ("Thai", "Greek")  # saved in turn, so every "remember" really changes the memory


def _message(sent: int) -> tuple[str, str]:
    """The kind and text of a user's message number `sent`."""
    kind = KINDS[sent % 4]
    return kind, {"remember": f"I like {CUISINES[sent // 4 % 2]} food.",
                  "question": "What food do I like?", "car": "Set the cabin to 21 degrees.",
                  "trip": "Plan my trip to Munich with a charging stop and lunch."}[kind]


def _failure(kind: str, body: dict[str, Any]) -> str | None:
    """Why a chat reply did not do what was asked; None if it did."""
    route = {"remember": "remember", "question": "question"}.get(kind, "action")
    tools = [a["tool"] for a in body.get("car_actions", [])]
    if body.get("route") != route:
        return f"route {body.get('route')}"
    if kind == "remember" and not body["memory_changes"]:
        return "nothing saved"
    if kind == "question" and body["reply"].startswith("Sorry"):
        return "no answer"
    if kind == "car" and tools != ["set_cabin_temperature"]:
        return f"car actions {tools}"
    if kind == "trip" and not ((body.get("trip") or {}).get("plan")
                               and tools == ["start_navigation"]):
        return f"trip failed: {body['reply'][:80]}"
    return None


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _percentile(values: list[float], share: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(share * len(ordered)))]


def _summary(latencies: list[float], wall: float, errors: int) -> dict[str, Any]:
    if not latencies:
        return {"done": 0, "errors": errors}
    return {"done": len(latencies), "errors": errors,
            "per_second": round(len(latencies) / wall, 1),
            "p50_ms": round(_percentile(latencies, 0.5) * 1000, 1),
            "p95_ms": round(_percentile(latencies, 0.95) * 1000, 1),
            "max_ms": round(max(latencies) * 1000, 1)}


async def _guest(client: httpx.AsyncClient) -> dict[str, str]:
    response = await client.post("/api/guest")
    response.raise_for_status()
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


async def _level(client: httpx.AsyncClient, scenario: str, users: int,
                 seconds: float) -> dict[str, Any]:
    """`users` users send requests one after another; each starts no new one after `seconds`.
    Per second = requests done right / time until the last one ended."""
    headers = [await _guest(client) for _ in range(users)] if scenario == "chat" else []
    latencies: dict[str, list[float]] = defaultdict(list)
    errors: dict[str, int] = defaultdict(int)
    reasons: Counter[str] = Counter()
    started, cpu = time.perf_counter(), time.process_time()
    end = started + seconds

    async def user(n: int) -> None:
        sent = 0
        while time.perf_counter() < end:
            kind, text = _message(sent) if scenario == "chat" else (scenario, "")
            sent += 1
            begun = time.perf_counter()
            try:
                if scenario == "page":
                    response = await client.get("/")
                elif scenario == "guest":
                    response = await client.post("/api/guest")
                else:
                    response = await client.post("/api/chat", headers=headers[n],
                                                 json={"message": text})
                problem = None if response.is_success else f"HTTP {response.status_code}"
                if problem is None and scenario == "chat":
                    problem = _failure(kind, response.json())
            except httpx.TransportError as error:
                problem = type(error).__name__
            if problem is None:
                latencies[kind].append(time.perf_counter() - begun)
            else:
                errors[kind] += 1
                reasons[f"{kind}: {problem}"] += 1

    await asyncio.gather(*(user(n) for n in range(users)))
    wall = time.perf_counter() - started
    everything = [x for values in latencies.values() for x in values]
    row = {"scenario": scenario, "users": users, "wall_s": round(wall, 1),
           "load_client_cpu": round((time.process_time() - cpu) / wall, 2),
           **_summary(everything, wall, sum(errors.values()))}
    if reasons:
        row["error_reasons"] = dict(reasons.most_common(5))
    if scenario == "chat":
        row["by_kind"] = {k: _summary(latencies[k], wall, errors[k]) for k in KINDS}
    return row


async def _measure(base: str, scenario: str, seconds: float) -> dict[str, Any]:
    """Wait for the server, warm it up, then run every level of one scenario."""
    limits = httpx.Limits(max_connections=max(USERS) + 5)
    async with httpx.AsyncClient(base_url=base, timeout=60, limits=limits) as client:
        for _ in range(150):
            try:
                if (await client.get("/api/health")).is_success:
                    break
            except httpx.TransportError:
                pass
            await asyncio.sleep(0.2)
        else:
            raise SystemExit("the API did not start")
        await _level(client, scenario, 1, 1.0)  # warm up (first imports, database tables)
        warm = (await client.get("/load/memory")).json()
        rows = []
        for users in USERS:
            rows.append(await _level(client, scenario, users, seconds))
            print(json.dumps(rows[-1])[:170], flush=True)
        memory = (await client.get("/load/memory")).json()
    return {"rows": rows, "server_memory_mb": {"after_warm_up": round(warm["now"], 1),
                                               "end": round(memory["now"], 1),
                                               "peak": round(memory["peak"], 1)}}


def _run_scenario(scenario: str, args: argparse.Namespace) -> dict[str, Any]:
    """Start a new API process on a new database, measure one scenario, stop the process."""
    port = _free_port()
    with (tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder,
          Path(folder, "server.log").open("w", encoding="utf-8") as log):
        env = {**os.environ, "LOAD_MODEL_SECONDS": str(args.model_seconds),
               "LOAD_JWT_SECRET": secrets.token_urlsafe(48),
               "LOAD_DATABASE_URL": f"sqlite+aiosqlite:///{Path(folder, 'load.db').as_posix()}"}
        server = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "load_app:create_load_app", "--factory",
             "--app-dir", str(ROOT / "eval"), "--host", "127.0.0.1", "--port", str(port),
             "--no-server-header"],
            env=env, stdout=log, stderr=subprocess.STDOUT)
        try:
            return asyncio.run(_measure(f"http://127.0.0.1:{port}", scenario, args.seconds))
        except BaseException:
            log.flush()
            print("last lines of the server log:", *Path(log.name).read_text(
                encoding="utf-8").splitlines()[-20:], sep="\n", file=sys.stderr)
            raise
        finally:
            _stop(server)


def _stop(server: subprocess.Popen) -> None:
    """Stop the server. On Windows the venv's python.exe starts the real one as a child."""
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(server.pid)], capture_output=True)
    else:
        server.terminate()
    server.wait(timeout=30)


def _commit() -> str:
    def git(*args: str) -> str:
        return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True).stdout
    changed = git("status", "--porcelain", "--", "src", "eval/load_app.py",
                  "eval/run_load_test.py").strip()
    return git("rev-parse", "--short", "HEAD").strip() + (
        " with uncommitted changes" if changed else "")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--name", required=True)
    parser.add_argument("--seconds", type=float, default=15.0, help="per scenario and level")
    parser.add_argument("--model-seconds", type=float, default=0.0,
                        help="each stand-in model call waits this long")
    parser.add_argument("--scenarios", nargs="+", choices=SCENARIOS, default=list(SCENARIOS))
    args = parser.parse_args()

    out: dict[str, Any] = {
        "name": args.name, "commit": _commit(), "model_seconds": args.model_seconds,
        "seconds_per_level": args.seconds,
        "machine": f"{platform.system()} {platform.release()}, {os.cpu_count()} logical CPUs, "
                   f"Python {platform.python_version()}; load and server on the same machine",
        "server": "one uvicorn process per scenario on a new database, no HTTPS proxy; the "
                  "trip planner runs inside it (A2A over HTTP without a network)",
        "scenarios": {}}
    for scenario in args.scenarios:
        out["scenarios"][scenario] = _run_scenario(scenario, args)
    RESULTS.mkdir(parents=True, exist_ok=True)
    path = RESULTS / f"load_{args.name}.json"
    path.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {path.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
