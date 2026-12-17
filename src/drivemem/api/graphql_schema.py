"""GraphQL API for a driver's own memories: view them with their sources, correct, delete.

Every resolver works on `info.context.memory`, a store handle for the logged-in driver only,
so there is no way to name another driver. Internal errors are hidden from the client; only
`UserError` messages are shown.
"""

from datetime import UTC, datetime

import strawberry
from graphql import GraphQLError
from strawberry.extensions import MaskErrors, MaxAliasesLimiter, MaxTokensLimiter, QueryDepthLimiter
from strawberry.fastapi import BaseContext
from strawberry.types import Info

from drivemem.api.accounts import Accounts
from drivemem.api.guests import Guests
from drivemem.assistant.context import describe_event
from drivemem.memory.store import DeletionRecord, DriverMemory, MemoryNotFound, MemoryRecord
from drivemem.schema import LEARNED_SOURCES, Event


class UserError(Exception):
    """An error whose message is safe to show to the driver."""


class Context(BaseContext):
    """Per request: the logged-in driver's memory handle."""

    def __init__(self, driver_id: str, memory: DriverMemory, accounts: Accounts,
                 guests: Guests | None = None) -> None:
        super().__init__()
        self.driver_id = driver_id
        self.memory = memory
        self.accounts = accounts
        self.guests = guests


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


@strawberry.type(description="A raw event a memory was learned from.")
class SourceEvent:
    id: str
    time: datetime
    kind: str
    text: str

    @classmethod
    def of(cls, event: Event) -> "SourceEvent":
        return cls(id=event.event_id, time=event.time, kind=event.kind, text=describe_event(event))


@strawberry.type(description="One version of a memory. Versions of one memory share lineageId.")
class Memory:
    id: int
    lineage_id: str
    topic: str
    value: str
    statement: str
    source: str = strawberry.field(description="chat, signal, calendar or correction")
    valid_from: datetime
    valid_to: datetime | None
    evidence_ids: strawberry.Private[list[str]]

    @strawberry.field(description="True if this version is the current one.")
    def current(self) -> bool:
        return self.valid_to is None

    @strawberry.field(description="Can be corrected by hand (habits found from car signals "
                                  "and the calendar can only be deleted).")
    def editable(self) -> bool:
        return self.valid_to is None and self.source not in LEARNED_SOURCES

    @strawberry.field(description="The raw events this version was learned from.")
    async def sources(self, info: Info[Context, None]) -> list[SourceEvent]:
        return [SourceEvent.of(e) for e in await info.context.memory.events(self.evidence_ids)]

    @classmethod
    def of(cls, m: MemoryRecord) -> "Memory":
        return cls(id=m.id, lineage_id=m.lineage_id, topic=m.topic, value=m.value,
                   statement=m.statement, source=m.source, valid_from=m.valid_from,
                   valid_to=m.valid_to, evidence_ids=list(m.evidence))


@strawberry.type(description="A deletion. The deleted content itself is not kept.")
class Deletion:
    deleted_at: datetime
    requested_by: str
    memory_versions_removed: int
    events_removed: int

    @classmethod
    def of(cls, d: DeletionRecord) -> "Deletion":
        return cls(deleted_at=d.deleted_at, requested_by=d.requested_by,
                   memory_versions_removed=d.rows_removed, events_removed=d.events_removed)


@strawberry.type
class Me:
    driver_id: str
    username: str | None
    current_memories: int
    stored_events: int
    guest_until: datetime | None = strawberry.field(
        description="When this guest session ends and all its data is erased; null for an "
                    "account.")


@strawberry.type
class Query:
    @strawberry.field(description="The logged-in driver.")
    async def me(self, info: Info[Context, None]) -> Me:
        ctx = info.context
        return Me(driver_id=ctx.driver_id, username=await ctx.accounts.username(ctx.driver_id),
                  current_memories=len(await ctx.memory.active()),
                  stored_events=await ctx.memory.count_events(),
                  guest_until=await ctx.guests.expires_at(ctx.driver_id) if ctx.guests else None)

    @strawberry.field(description="Current memories, or all versions with includeHistory.")
    async def memories(self, info: Info[Context, None],
                       include_history: bool = False) -> list[Memory]:
        memory = info.context.memory
        records = await (memory.everything() if include_history else memory.active())
        return [Memory.of(m) for m in records]

    @strawberry.field(description="The deletion log, newest first.")
    async def deletions(self, info: Info[Context, None]) -> list[Deletion]:
        return [Deletion.of(d) for d in await info.context.memory.deletions()]


@strawberry.type
class Mutation:
    @strawberry.mutation(description="Correct the value of a current memory. The old value is "
                                     "kept as history.")
    async def correct_memory(self, info: Info[Context, None], id: int, value: str) -> Memory:
        value = value.strip()
        if not 1 <= len(value) <= 200:
            raise UserError("value must be 1 to 200 characters")
        memory, now = info.context.memory, _now()
        target = next((m for m in await memory.active() if m.id == id), None)
        if target is None:
            raise UserError("no current memory with this id")
        if target.source in LEARNED_SOURCES:
            raise UserError("this habit is learned from the car and calendar; delete it instead")
        event = Event(event_id=f"{memory.driver_id}-fix-{now:%Y%m%d%H%M%S%f}",
                      driver_id=memory.driver_id, time=now, kind="correction",
                      payload={"topic": target.topic, "value": value})
        await memory.add_events([event])
        try:
            new = await memory.update(id, value=value, source="correction", at=now,
                                      evidence=[event.event_id],
                                      statement=f"The driver set {target.topic} to {value}.")
        except MemoryNotFound as exc:
            raise UserError("no current memory with this id") from exc
        return Memory.of(new)

    @strawberry.mutation(description="Delete a memory, all its versions and the raw events it "
                                     "was learned from.")
    async def delete_memory(self, info: Info[Context, None], id: int) -> Deletion:
        memory = info.context.memory
        try:
            await memory.delete(id, at=_now(), requested_by="driver (web)")
        except MemoryNotFound as exc:
            raise UserError("no memory with this id") from exc
        return Deletion.of((await memory.deletions())[0])

    @strawberry.mutation(description='Delete every memory and event. confirm must be "ERASE".')
    async def erase_everything(self, info: Info[Context, None], confirm: str) -> Deletion:
        if confirm != "ERASE":
            raise UserError('type "ERASE" to confirm')
        memory = info.context.memory
        await memory.erase(at=_now(), requested_by="driver (web)")
        return Deletion.of((await memory.deletions())[0])


def _mask(error: GraphQLError) -> bool:
    """Hide everything except UserError and query validation errors."""
    return error.original_error is not None and not isinstance(error.original_error, UserError)


schema = strawberry.Schema(
    query=Query, mutation=Mutation,
    extensions=[lambda: QueryDepthLimiter(max_depth=6),
                lambda: MaxAliasesLimiter(max_alias_count=10),
                lambda: MaxTokensLimiter(max_token_count=1000),
                lambda: MaskErrors(should_mask_error=_mask)])
