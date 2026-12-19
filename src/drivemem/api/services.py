"""Everything the API needs, created once at startup (never per request)."""

import asyncio
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Protocol

import httpx
from langchain_core.language_models import BaseChatModel

from drivemem.agents.assistant import PlannerClient
from drivemem.agents.planner import build_planner_app
from drivemem.agents.scope import ScopeGate, ScopeLike
from drivemem.api.accounts import Accounts
from drivemem.api.auth import LoginThrottle
from drivemem.api.guests import Guests
from drivemem.api.owner import ensure_owner
from drivemem.assistant.answer import Assistant, Reply
from drivemem.assistant.context import Context
from drivemem.assistant.router import Router, RouterLike
from drivemem.car.vehicle import CarState
from drivemem.config import Settings
from drivemem.llm import make_llm
from drivemem.memory.extractor import Extractor, LLMExtractor
from drivemem.memory.store import MemoryStore

PLANNER_URL = "http://planner.internal"


class Answerer(Protocol):
    """Anything that answers a question from a context (the LLM assistant, or a fake)."""

    async def ask(self, question: str, context: Context, now: datetime) -> Reply: ...


@dataclass
class Brains:
    """The model-backed parts. Tests pass fakes instead."""

    router: RouterLike
    extractor: Extractor
    answerer: Answerer
    agent_llm: BaseChatModel
    planner_llm: BaseChatModel
    scope: ScopeLike | None = None  # the check before the agent's tool loop (None: no check)


def make_brains(settings: Settings) -> Brains:
    """All parts on the configured chat model (one client, shared)."""
    if settings.llm_provider == "openai" and not settings.llm_api_key.get_secret_value():
        raise RuntimeError("LLM_API_KEY is missing in .env")
    llm = make_llm(settings)
    return Brains(Router(llm), LLMExtractor(llm), Assistant(llm), llm, llm, ScopeGate(llm))


@dataclass
class Services:
    """Shared state of the running API."""

    settings: Settings
    store: MemoryStore
    accounts: Accounts
    brains: Brains
    planner_http: httpx.AsyncClient
    planner: PlannerClient
    throttle: LoginThrottle
    guests: Guests
    cars: dict[str, CarState] = field(default_factory=dict)  # simulated car per driver
    locks: defaultdict[str, asyncio.Lock] = field(
        default_factory=lambda: defaultdict(asyncio.Lock))  # one message at a time per driver

    def car(self, driver_id: str) -> CarState:
        """The driver's simulated car (created on first use, kept in memory)."""
        return self.cars.setdefault(driver_id, CarState())

    async def end_guests(self, now: datetime) -> list[str]:
        """Erase guests whose time is over, with their simulated cars."""
        ended = await self.guests.remove_expired(now)
        for driver_id in ended:
            self.cars.pop(driver_id, None)
            self.locks.pop(driver_id, None)
        return ended

    async def close(self) -> None:
        """Close connections."""
        await self.planner_http.aclose()
        await self.store.close()


async def start_services(settings: Settings, brains: Brains | None = None) -> Services:
    """Open the database, create tables, and connect to the trip planner (its own service if
    PLANNER_URL is set, otherwise started inside this process)."""
    store = MemoryStore(settings.database_url)
    await store.create_tables()
    accounts = Accounts(store.engine)
    await accounts.create_tables()
    guests = Guests(store, settings)
    await guests.create_tables()
    await ensure_owner(settings, accounts, store, guests.templates,
                       datetime.now(UTC).replace(tzinfo=None))
    brains = brains or make_brains(settings)
    timeout = settings.llm_timeout * 4
    if settings.planner_url:
        base_url = settings.planner_url.rstrip("/")
        http = httpx.AsyncClient(base_url=base_url, timeout=timeout)
    else:
        base_url = PLANNER_URL
        planner_app = build_planner_app(brains.planner_llm, base_url)
        http = httpx.AsyncClient(transport=httpx.ASGITransport(app=planner_app),
                                 base_url=base_url, timeout=timeout)
    return Services(settings=settings, store=store, accounts=accounts, brains=brains,
                    planner_http=http, planner=PlannerClient(http, base_url),
                    throttle=LoginThrottle(settings.login_max_failures,
                                           settings.login_pause_seconds),
                    guests=guests)
