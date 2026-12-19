"""The check before the tool loop: which tools a request gets, without a real model."""

import importlib.util
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableLambda
from langchain_core.tools import StructuredTool
from mcp import Client

from drivemem import task_scoring
from drivemem.agents.scope import Scope, ScopeCheck, ScopeGate, offered_tools
from drivemem.car.vehicle import COMFORT_TOOLS, CarState, make_car_server
from drivemem.llm import Usage
from drivemem.sim import catalog as cat
from drivemem.sim.tasks import COMFORT, TRIP

ROOT = Path(__file__).resolve().parents[1]
NAMES = ["set_cabin_temperature", "set_drive_mode", "play_music", "start_navigation",
         "get_vehicle_status", "plan_trip"]


def tool(name: str) -> StructuredTool:
    async def noop() -> str:
        return ""
    return StructuredTool.from_function(coroutine=noop, name=name, description=name)


def check(trip: bool, car_settings: bool) -> ScopeCheck:
    return ScopeCheck(Scope(trip=trip, car_settings=car_settings))


def test_left_out_fields_never_take_a_tool_away_and_are_recorded() -> None:
    empty = Scope.model_validate({})
    assert (empty.trip, empty.car_settings, empty.left_out) == (False, True,
                                                                ("trip", "car_settings"))
    assert Scope(trip=True, car_settings=False).left_out == ()
    assert not ScopeCheck(Scope.model_validate({"car_settings": False})).only_trip
    only_trip_said = Scope.model_validate({"trip": True})
    assert only_trip_said.left_out == ("car_settings",)
    assert not ScopeCheck(only_trip_said).only_trip


@pytest.mark.parametrize(("trip", "car_settings", "removed"),
                         [(True, False, True), (True, True, False), (False, False, False),
                          (False, True, False)])
def test_only_a_pure_trip_loses_the_comfort_tools(trip: bool, car_settings: bool,
                                                  removed: bool) -> None:
    tools = [tool(n) for n in NAMES]
    kept = {t.name for t in offered_tools(tools, check(trip, car_settings))}
    assert kept == (set(NAMES) - COMFORT_TOOLS if removed else set(NAMES))


def test_no_check_or_a_failed_check_keeps_every_tool() -> None:
    tools = [tool(n) for n in NAMES]
    for failed in (None, ScopeCheck(None, Usage(calls=1), 0.2, "TimeoutError: slow")):
        assert [t.name for t in offered_tools(tools, failed)] == NAMES


async def test_comfort_tools_are_real_car_tools_and_scored_as_such() -> None:
    async with Client(make_car_server(CarState())) as client:
        names = {t.name for t in (await client.list_tools()).tools}
    assert names >= COMFORT_TOOLS
    assert task_scoring.COMFORT_TOOLS is COMFORT_TOOLS


def gate_returning(reply: object) -> ScopeGate:
    """A check whose model call returns `reply`, or raises it if it is an exception."""
    def answer(_: object) -> dict:
        if isinstance(reply, Exception):
            raise reply
        return {"raw": AIMessage(""), "parsed": reply, "parsing_error": "bad json"}
    gate = ScopeGate.__new__(ScopeGate)
    gate._chain = RunnableLambda(answer)  # noqa: SLF001
    return gate


async def test_gate_returns_failures_instead_of_raising() -> None:
    ok = await gate_returning(Scope(trip=True, car_settings=False)).check("Navigate home.")
    assert ok.only_trip and ok.error is None and ok.usage.calls == 1
    unparsed = await gate_returning(None).check("Navigate home.")
    assert unparsed.scope is None and unparsed.error.startswith("parse:")
    failed = await gate_returning(TimeoutError("slow")).check("Navigate home.")
    assert failed.scope is None and failed.usage.calls == 1 and not failed.only_trip
    partial = await gate_returning(Scope.model_validate({"trip": True})).check("Navigate home.")
    assert partial.error == "left out: car_settings" and not partial.only_trip


def test_probe_uses_no_sentence_of_the_test_split() -> None:
    spec = importlib.util.spec_from_file_location("probe", ROOT / "eval/run_scope_probe.py")
    probe = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(probe)
    messages = [*probe.KEEP, *probe.REMOVE, *probe.EITHER]
    test_split = [COMFORT["test"], *cat.SMALL_TALK["test"],
                  *(t["test"] for t in cat.ONE_TIME.values())]
    trip_start = TRIP["test"].split("{city}")[0]
    assert len(set(messages)) == len(messages)
    for text in messages:
        assert text not in test_split and not text.startswith(trip_start), text
        for template in (t["test"] for t in cat.ONE_TIME.values()):
            assert not text.startswith(template.split("{v}")[0]), text
