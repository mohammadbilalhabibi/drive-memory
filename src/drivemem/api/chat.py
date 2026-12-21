"""One chat message: store it, update memories, then reply by the route the router chose.

- remember: code says exactly what was saved, changed, deleted or not saved (no LLM text)
- question: the measured answerer of stage 3, with the memories and events it used
- action:   the agent of stage 4 (car over MCP, trip planner over A2A)
"""

import asyncio
import time
import uuid
from datetime import datetime
from typing import Any, Literal

from mcp import Client
from pydantic import BaseModel

from drivemem.agents.assistant import run_assistant
from drivemem.api.services import Services
from drivemem.assistant.context import describe_event, memory_context
from drivemem.car.vehicle import make_car_server
from drivemem.memory.extractor import Operation
from drivemem.memory.store import DriverMemory, MemoryRecord
from drivemem.memory.writer import MAX_DELETES_PER_MESSAGE, WriteStats, apply_changes, bulk_deletes
from drivemem.schema import Event


class MemoryChange(BaseModel):
    """A change the message caused in the driver's memories."""

    change: Literal["added", "updated", "deleted", "not saved", "not deleted"]
    topic: str
    value: str | None = None
    old_value: str | None = None
    reason: str | None = None


class SourceEvent(BaseModel):
    """An event behind a memory."""

    time: datetime
    kind: str
    text: str


class Source(BaseModel):
    """A memory the answer used, with the events it was learned from."""

    topic: str
    value: str
    current: bool
    since: datetime
    until: datetime | None
    learned_from: str
    events: list[SourceEvent]


class TripInfo(BaseModel):
    """What was sent to the trip planner and what came back."""

    destination: str
    sent_to_planner: list[str]
    kept_in_car: int  # sensor and calendar memories the model asked to send; code kept them
    plan: dict[str, Any] | None
    problems: list[str]


class ChatResponse(BaseModel):
    """The reply and everything that explains it."""

    reply: str
    route: Literal["remember", "question", "action"]
    memory_changes: list[MemoryChange]
    sources: list[Source] = []
    car_actions: list[dict[str, Any]] = []
    trip: TripInfo | None = None
    llm_calls: int
    cost_usd: float
    seconds: float


def _changes(before: list[MemoryRecord], after: list[MemoryRecord],
             ops: list[Operation]) -> list[MemoryChange]:
    """Compare current memories before and after the write path."""
    old = {m.lineage_id: m for m in before}
    new = {m.lineage_id: m for m in after}
    out = [MemoryChange(change="deleted", topic=m.topic, value=m.value)
           for lid, m in old.items() if lid not in new]
    for lid, m in new.items():
        if lid not in old:
            out.append(MemoryChange(change="added", topic=m.topic, value=m.value))
        elif old[lid].value != m.value:
            out.append(MemoryChange(change="updated", topic=m.topic, value=m.value,
                                    old_value=old[lid].value))
    if too_many := bulk_deletes(ops, before):
        out.append(MemoryChange(change="not deleted", topic=f"{too_many} memories",
                                reason=f"one message deletes at most {MAX_DELETES_PER_MESSAGE}"))
    for op in ops:
        if op.action != "delete" and op.about != "driver":
            out.append(MemoryChange(change="not saved", topic=op.topic, value=op.value,
                                    reason="it is about someone else"))
        elif op.action != "delete" and not op.lasting:
            out.append(MemoryChange(change="not saved", topic=op.topic, value=op.value,
                                    reason="it sounds like a one-time wish"))
    return out


def confirmation(changes: list[MemoryChange]) -> str:
    """The reply for the remember route, written by code from what really happened."""
    lines = []
    for c in changes:
        if c.change == "added":
            lines.append(f"I'll remember: {c.topic} is {c.value}.")
        elif c.change == "updated":
            lines.append(f"Updated: {c.topic} is now {c.value} (before: {c.old_value}).")
        elif c.change == "deleted":
            lines.append(f"Forgotten: {c.topic}. I deleted it and the messages it came from.")
        elif c.change == "not deleted":
            lines.append(f"I did not delete {c.topic} at once: {c.reason}. To erase "
                         "everything, use \"Erase everything\" on the Memories tab.")
        else:
            lines.append(f"I did not save \"{c.topic}: {c.value}\", because {c.reason}.")
    return " ".join(lines) or "Okay. There was nothing for me to remember."


async def _sources(memory: DriverMemory, records: list[MemoryRecord]) -> list[Source]:
    out = []
    for m in records:
        events = await memory.events(list(m.evidence))
        out.append(Source(topic=m.topic, value=m.value, current=m.valid_to is None,
                          since=m.valid_from, until=m.valid_to, learned_from=m.source,
                          events=[SourceEvent(time=e.time, kind=e.kind, text=describe_event(e))
                                  for e in events]))
    return out


async def handle_message(services: Services, driver_id: str, text: str,
                         now: datetime) -> ChatResponse:
    """Process one message of one driver. Messages of the same driver run one at a time."""
    async with services.locks[driver_id]:
        return await _handle(services, driver_id, text, now)


async def _handle(services: Services, driver_id: str, text: str, now: datetime) -> ChatResponse:
    started = time.perf_counter()
    brains, settings = services.brains, services.settings
    memory = services.store.driver(driver_id)
    event = Event(event_id=f"{driver_id}-c-{uuid.uuid4().hex[:12]}", driver_id=driver_id,
                  time=now, kind="chat", payload={"text": text})
    await memory.add_events([event])
    shown = await memory.active()
    routing, extraction = await asyncio.gather(
        brains.router.route(text), brains.extractor.extract(text, now, shown))
    await apply_changes(memory, extraction.operations, shown, event, WriteStats())
    changes = _changes(shown, await memory.active(), extraction.operations)
    usage = routing.usage + extraction.usage
    route = routing.intent or "question"  # safe fallback: answering never acts on the car
    response: dict[str, Any] = {"route": route, "memory_changes": changes}

    if route == "remember":
        response["reply"] = confirmation(changes)
    elif route == "question":
        context = memory_context(await memory.everything())
        reply = await brains.answerer.ask(text, context, now)
        usage = usage + reply.usage
        if reply.answer is None:
            response["reply"] = "Sorry, I could not answer that just now. Please try again."
        else:
            response["reply"] = reply.answer.answer
            used = [context.memories[n - 1] for n in dict.fromkeys(reply.answer.used)
                    if 1 <= n <= len(context.memories)]
            response["sources"] = await _sources(memory, used)
    else:
        car = services.car(driver_id)
        done_before = len(car.actions)
        async with Client(make_car_server(car)) as car_client:
            run = await run_assistant(brains.agent_llm, text, now, await memory.everything(),
                                      car_client, services.planner, scope=brains.scope)
        usage = usage + run.usage + run.planner_usage
        response["reply"] = run.loop.final_text or "Sorry, that did not work. Please try again."
        response["car_actions"] = [{"tool": name, **args}
                                   for name, args in car.actions[done_before:]]
        if run.trips:
            trip = run.trips[-1]
            response["trip"] = TripInfo(
                destination=trip.destination, sent_to_planner=[m.statement for m in trip.shared],
                kept_in_car=len(trip.blocked), plan=trip.reply.get("plan"),
                problems=list(trip.reply.get("problems", [])))
    return ChatResponse(**response, llm_calls=usage.calls,
                        cost_usd=round(usage.cost_usd(settings), 6),
                        seconds=round(time.perf_counter() - started, 2))
