"""The tool loop both agents use: the model calls tools until it answers, built with LangGraph."""

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Annotated, Any, TypedDict

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, AnyMessage
from langchain_core.tools import BaseTool
from langgraph.errors import GraphRecursionError
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.graph.state import CompiledStateGraph
from langgraph.prebuilt import ToolNode, tools_condition

from drivemem.llm import Usage

# Some models (Amazon Nova) wrap their answer in tags or add <thinking> text.
_MODEL_TAGS = re.compile(r"<thinking>.*?</thinking>|</?response>", re.DOTALL)


class LoopState(TypedDict):
    """Conversation so far."""

    messages: Annotated[list[AnyMessage], add_messages]


@dataclass
class LoopResult:
    """Final messages, every tool call the model asked for, tokens used, and an error if the
    loop failed (when the turn limit stops a run, the calls of its last turn did not run)."""

    messages: list[AnyMessage]
    tool_calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    error: str | None = None

    @property
    def final_text(self) -> str:
        """The model's last message without tool calls (its answer), as plain text: without
        reasoning blocks or the tags some models put around the answer."""
        for m in reversed(self.messages):
            if isinstance(m, AIMessage) and not m.tool_calls:
                return _MODEL_TAGS.sub("", m.text).strip()
        return ""


def build_loop(llm: BaseChatModel, tools: Sequence[BaseTool],
               stop_after: frozenset[str] = frozenset()) -> CompiledStateGraph:
    """Graph: model -> tools -> model ... until the model answers or calls a `stop_after` tool."""
    model = llm.bind_tools(list(tools))

    async def agent(state: LoopState) -> dict:
        return {"messages": [await model.ainvoke(state["messages"])]}

    def after_tools(state: LoopState) -> str:
        last = next(m for m in reversed(state["messages"]) if isinstance(m, AIMessage))
        return END if any(c["name"] in stop_after for c in last.tool_calls) else "agent"

    graph = StateGraph(LoopState)
    graph.add_node("agent", agent)
    graph.add_node("tools", ToolNode(list(tools), handle_tool_errors=True))
    graph.add_edge(START, "agent")
    graph.add_conditional_edges("agent", tools_condition)
    graph.add_conditional_edges("tools", after_tools, ["agent", END])
    return graph.compile()


async def run_loop(graph: CompiledStateGraph, messages: list[AnyMessage],
                   max_model_calls: int = 6) -> LoopResult:
    """Run the graph; more than `max_model_calls` model turns counts as a failure. A failed
    run keeps the messages up to the failure, so its tool calls and tokens still count."""
    out, error = list(messages), None
    try:
        async for state in graph.astream({"messages": messages},
                                         {"recursion_limit": 2 * max_model_calls + 1},
                                         stream_mode="values"):
            out = state["messages"]
    except GraphRecursionError:
        error = f"stopped: more than {max_model_calls} model turns"
    except Exception as exc:  # one failed task must not stop an evaluation
        error = f"{type(exc).__name__}: {exc}"[:300]
    result = LoopResult(list(out), error=error)
    for m in result.messages:
        if isinstance(m, AIMessage):
            result.usage = result.usage + Usage.from_message(m)
            result.tool_calls += [(c["name"], dict(c["args"])) for c in m.tool_calls]
    return result
