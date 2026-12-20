"""Fake chat model for tests: replies decided by a function of the conversation so far."""

from collections.abc import Callable
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from drivemem.agents.scope import Scope, ScopeCheck
from drivemem.llm import Usage


class Scripted(BaseChatModel):
    """Replies with tool calls decided by a function of the conversation so far."""

    script: Callable[[list[BaseMessage]], AIMessage]
    bound: list[str] = []  # names of the tools the model was last given

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools: Any, **kwargs: Any) -> "Scripted":  # noqa: ARG002
        self.bound = [getattr(t, "name", None) or t.__name__ for t in tools]  # a tool or a schema
        return self

    def _generate(self, messages: list[BaseMessage], stop: Any = None, run_manager: Any = None,
                  **kwargs: Any) -> ChatResult:
        return ChatResult(generations=[ChatGeneration(message=self.script(messages))])


def call(name: str, args: dict, n: int = 0) -> AIMessage:
    """A model turn that calls one tool."""
    return AIMessage("", tool_calls=[{"name": name, "args": args, "id": f"{name}-{n}"}])


def tool_results(messages: list[BaseMessage]) -> list[ToolMessage]:
    """The tool results so far."""
    return [m for m in messages if isinstance(m, ToolMessage)]


class FakeScope:
    """A check before the tool loop that always gives the same answer (None: the call failed)."""

    def __init__(self, trip: bool | None, car_settings: bool = False) -> None:
        self.scope = None if trip is None else Scope(trip=trip, car_settings=car_settings)
        self.requests: list[str] = []

    async def check(self, request: str) -> ScopeCheck:
        self.requests.append(request)
        error = "parse: no reply" if self.scope is None else None
        return ScopeCheck(self.scope, Usage(calls=1, input_tokens=50, output_tokens=5), 0.1, error)
