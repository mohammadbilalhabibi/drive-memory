"""The web API with stand-in model parts, started by eval/run_load_test.py. Never deployed.

The stand-ins answer at once (or after LOAD_MODEL_SECONDS), so the load test measures the app
itself: web server, database, memory writes, the agent's tool loop, the car and maps MCP
servers and the A2A call to the trip planner (here inside the same process, over HTTP without
a network). Limits are lifted because every request comes from this computer.
"""

import asyncio
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from drivemem.agents.scope import Scope, ScopeCheck
from drivemem.api.app import create_app
from drivemem.api.services import Brains
from drivemem.assistant.answer import Answer, Reply
from drivemem.assistant.context import Context
from drivemem.assistant.router import Routing
from drivemem.config import Settings
from drivemem.llm import Usage
from drivemem.memory.extractor import Extraction, Operation
from drivemem.memory.store import MemoryRecord

DELAY = float(os.environ.get("LOAD_MODEL_SECONDS", "0"))  # each stand-in model call waits this
UNLIMITED = 10**9
CALL = Usage(calls=1, input_tokens=1000, output_tokens=20)
ROUTES = {"remember": "remember", "question": "question", "car": "action", "trip": "action"}


def kind(text: str) -> str:
    """Which of the load test's four messages this is (eval/run_load_test.py)."""
    if "trip" in text:
        return "trip"
    if "cabin" in text:
        return "car"
    return "remember" if text.startswith("I ") else "question"


class Router:
    async def route(self, text: str) -> Routing:
        await asyncio.sleep(DELAY)
        return Routing(ROUTES[kind(text)], CALL)  # type: ignore[arg-type]


class Extractor:
    """Saves the favourite cuisine the first time and updates it after that."""

    async def extract(self, text: str, at: datetime, memories: list[MemoryRecord]) -> Extraction:
        await asyncio.sleep(DELAY)
        if kind(text) != "remember":
            return Extraction([], CALL)
        value = text.split()[2]  # "I like Thai food."
        number = next((i for i, m in enumerate(memories, 1) if m.topic == "favourite cuisine"),
                      None)
        op = Operation(action="update" if number else "add", about="driver", lasting=True,
                       memory_id=number, topic="favourite cuisine", value=value,
                       statement=f"The driver likes {value} food.")
        return Extraction([op], CALL)


class Answerer:
    async def ask(self, question: str, context: Context, now: datetime) -> Reply:
        await asyncio.sleep(DELAY)
        used = [i for i, m in enumerate(context.memories, 1) if m.topic == "favourite cuisine"]
        return Reply(Answer(answer="You like Thai food.", known=bool(used), values=["Thai"],
                            used=used[-1:]), CALL)


class ScopeCheckStandIn:
    async def check(self, request: str) -> ScopeCheck:
        await asyncio.sleep(DELAY)
        trip = kind(request) == "trip"
        return ScopeCheck(Scope(trip=trip, car_settings=not trip), CALL, DELAY)


def _call(name: str, args: dict[str, Any], n: int) -> AIMessage:
    return AIMessage("", tool_calls=[{"name": name, "args": args, "id": f"{name}-{n}"}])


class StandIn(BaseChatModel):
    """A chat model whose next turn is decided by `step` from the conversation so far."""

    @property
    def _llm_type(self) -> str:
        return "load-test"

    def bind_tools(self, tools: Any, **kwargs: Any) -> "StandIn":  # noqa: ARG002
        return self

    def step(self, messages: list[BaseMessage], done: list[ToolMessage]) -> AIMessage:
        raise NotImplementedError

    def _result(self, messages: list[BaseMessage]) -> ChatResult:
        done = [m for m in messages if isinstance(m, ToolMessage)]
        return ChatResult(generations=[ChatGeneration(message=self.step(messages, done))])

    def _generate(self, messages: list[BaseMessage], stop: Any = None, run_manager: Any = None,
                  **kwargs: Any) -> ChatResult:
        return self._result(messages)

    async def _agenerate(self, messages: list[BaseMessage], stop: Any = None,
                         run_manager: Any = None, **kwargs: Any) -> ChatResult:
        await asyncio.sleep(DELAY)
        return self._result(messages)


class Assistant(StandIn):
    """Sets the cabin to 21 °C (2 calls), or plans a trip and starts navigation (3 calls)."""

    def step(self, messages: list[BaseMessage], done: list[ToolMessage]) -> AIMessage:
        if kind(str(messages[1].content).rsplit("Request from the driver:", 1)[-1]) != "trip":
            return _call("set_cabin_temperature", {"celsius": 21}, 0) if not done \
                else AIMessage("Done, 21 °C.")
        if not done:
            return _call("plan_trip", {"destination": "Munich", "stops": ["charging", "lunch"]},
                         0)
        if len(done) == 1:
            try:
                plan = json.loads(str(done[0].content))
            except ValueError:
                return AIMessage("Sorry, the planner failed.")
            return _call("start_navigation", {"destination": "Munich", "route": plan["route"],
                                              "stops": plan["stops"]}, 1)
        return AIMessage("Route set, with a charger and lunch.")


class Planner(StandIn):
    """Looks up routes, chargers and restaurants over the maps MCP server, then submits a plan
    (4 calls)."""

    def step(self, messages: list[BaseMessage], done: list[ToolMessage]) -> AIMessage:
        steps = [("get_route_options", {"destination": "Munich"}),
                 ("find_charging_stations", {"destination": "Munich", "near": "cafe"}),
                 ("find_restaurants", {"destination": "Munich", "cuisine": "Thai", "diet": None}),
                 ("submit_plan", {"route_id": "MUN-avoid_tolls", "charging_station_id": "MUN-C1",
                                  "restaurant_id": "MUN-R23", "summary": "Toll-free, café."})]
        if len(done) < len(steps):
            return _call(*steps[len(done)], len(done))
        return AIMessage("Plan submitted.")


def memory_mb() -> dict[str, float]:
    """This process's memory now and at its peak, in MB (Windows and Linux)."""
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        class Counters(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD),
                        ("peak", ctypes.c_size_t), ("now", ctypes.c_size_t),
                        *[(f"other{i}", ctypes.c_size_t) for i in range(6)]]

        counters = Counters(cb=ctypes.sizeof(Counters))
        current = ctypes.windll.kernel32.GetCurrentProcess
        current.restype = wintypes.HANDLE
        read = ctypes.windll.psapi.GetProcessMemoryInfo
        read.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
        read(current(), ctypes.byref(counters), counters.cb)
        return {"now": counters.now / 2**20, "peak": counters.peak / 2**20}
    fields = dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines())
    return {"now": int(fields["VmRSS"].split()[0]) / 1024,
            "peak": int(fields["VmHWM"].split()[0]) / 1024}


def create_load_app() -> FastAPI:
    """The API on a new database (LOAD_DATABASE_URL), with stand-ins and no limits."""
    settings = Settings(_env_file=None, database_url=os.environ["LOAD_DATABASE_URL"],
                        jwt_secret=os.environ["LOAD_JWT_SECRET"], planner_url="",
                        daily_message_limit=UNLIMITED, total_daily_message_limit=UNLIMITED,
                        guest_daily_limit=UNLIMITED, guest_per_ip_daily=UNLIMITED)
    app = create_app(settings, Brains(Router(), Extractor(), Answerer(), Assistant(), Planner(),
                                      ScopeCheckStandIn()))
    app.get("/load/memory")(memory_mb)
    return app
