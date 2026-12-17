"""The agent chain without a real model: MCP car and maps servers, A2A planner, scoring."""

from collections.abc import Callable
from datetime import datetime
from typing import Any

import httpx
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from mcp import Client

from drivemem.agents.assistant import PlannerClient, run_assistant
from drivemem.agents.planner import build_planner_app, check_plan
from drivemem.car import maps
from drivemem.car.vehicle import CarState, make_car_server
from drivemem.memory.store import MemoryRecord
from drivemem.sim.models import Fact
from drivemem.sim.tasks import Task
from drivemem.task_scoring import classify_shared, score_comfort, score_trip

NOW = datetime(2026, 3, 2, 8)
BASE = "http://planner.test"


class Scripted(BaseChatModel):
    """Replies with tool calls decided by a function of the conversation so far."""

    script: Callable[[list[BaseMessage]], AIMessage]

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools: Any, **kwargs: Any) -> "Scripted":  # noqa: ARG002
        return self

    def _generate(self, messages: list[BaseMessage], stop: Any = None, run_manager: Any = None,
                  **kwargs: Any) -> ChatResult:
        return ChatResult(generations=[ChatGeneration(message=self.script(messages))])


def call(name: str, args: dict, n: int = 0) -> AIMessage:
    return AIMessage("", tool_calls=[{"name": name, "args": args, "id": f"{name}-{n}"}])


def tool_results(messages: list[BaseMessage]) -> list[ToolMessage]:
    return [m for m in messages if isinstance(m, ToolMessage)]


def planner_script(messages: list[BaseMessage]) -> AIMessage:
    """Looks up places, uses a shared vegan preference if there is one, submits a plan."""
    done = tool_results(messages)
    vegan = "vegan" in str(messages[1].content)
    steps = [call("get_route_options", {"destination": "Munich"}, 0),
             call("find_charging_stations", {"destination": "Munich", "near": "cafe"}, 1),
             call("find_restaurants", {"destination": "Munich", "cuisine": "Thai",
                                       "diet": "vegan" if vegan else None}, 2),
             call("submit_plan", {"route_id": "MUN-avoid_tolls", "charging_station_id": "MUN-C1",
                                  "restaurant_id": "MUN-R21" if vegan else "MUN-R23",
                                  "summary": "Toll-free with a café charger."}, 3)]
    return steps[len(done)]


def memory(n: int, topic: str, value: str, statement: str, current: bool = True) -> MemoryRecord:
    return MemoryRecord(id=n, driver_id="dev-001", lineage_id=f"l{n}", topic=topic, value=value,
                        statement=statement, source="chat", valid_from=datetime(2026, 1, 5),
                        valid_to=None if current else datetime(2026, 2, 1), evidence=[f"e{n}"])


MEMORIES = [memory(1, "diet", "vegan", "The driver eats vegan."),
            memory(2, "partner's name", "Lena", "The driver's partner is Lena."),
            memory(3, "diet", "vegetarian", "The driver ate vegetarian.", current=False),
            memory(4, "drive mode", "eco", "The driver usually drives in eco mode.").model_copy(
                update={"source": "signal"})]
FACTS = [Fact(driver_id="dev-001", key="diet", value="vegan", source="chat",
              valid_from=datetime(2026, 1, 5)),
         Fact(driver_id="dev-001", key="partner", value="Lena", source="chat",
              valid_from=datetime(2026, 1, 5))]
TRIP = Task(task_id="dev-001-t1", driver_id="dev-001", split="dev", kind="trip", text="",
            asked_at=NOW, destination="Munich", diet="vegan", needed_keys=["diet"])


async def test_car_tools_record_actions_and_reject_bad_values() -> None:
    car = CarState()
    async with Client(make_car_server(car)) as client:
        ok = await client.call_tool("set_cabin_temperature", {"celsius": 21})
        bad = await client.call_tool("set_cabin_temperature", {"celsius": 40})
        status = await client.call_tool("get_vehicle_status", {})
    assert not ok.is_error and bad.is_error
    assert car.actions == [("set_cabin_temperature", {"celsius": 21.0})]
    assert status.structured_content["cabin_temperature"] == 21.0


async def test_maps_has_every_cuisine_and_diet_combination() -> None:
    async with Client(maps.make_maps_server()) as client:
        for cuisine in maps.CUISINES:
            for diet in maps.DIETS:
                found = await client.call_tool("find_restaurants", {
                    "destination": "Munich", "cuisine": cuisine, "diet": diet})
                assert found.structured_content["result"], (cuisine, diet)
        unknown = await client.call_tool("get_route_options", {"destination": "Atlantis"})
    assert unknown.is_error


def test_check_plan_rejects_invented_ids() -> None:
    good = {"route_id": "MUN-fastest", "charging_station_id": "MUN-C2", "restaurant_id": "MUN-R11"}
    assert check_plan("Munich", good) == []
    assert check_plan("Munich", {**good, "restaurant_id": "MUN-C1"})  # a station, not food
    assert check_plan("Munich", {**good, "route_id": "MUN-teleport"})


async def run_trip(policy: str, share: list[int]) -> tuple:
    """The assistant asks the planner over A2A (in-process HTTP), then starts navigation."""
    def assistant_script(messages: list[BaseMessage]) -> AIMessage:
        done = tool_results(messages)
        if not done:
            return call("plan_trip", {"destination": "Munich", "stops": ["charging", "lunch"],
                                      "share": share})
        if len(done) == 1:
            plan = done[0].content
            restaurant = "MUN-R21" if "MUN-R21" in plan else "MUN-R23"
            return call("start_navigation", {"destination": "Munich", "route": "avoid_tolls",
                                             "stops": ["MUN-C1", restaurant]}, 1)
        return AIMessage("Route set, with a café charger and lunch.")

    app = build_planner_app(Scripted(script=planner_script), BASE)
    car = CarState()
    async with (httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE) as http,
                Client(make_car_server(car)) as car_client):
        run = await run_assistant(Scripted(script=assistant_script), "Plan my trip", NOW,
                                  MEMORIES, car_client, PlannerClient(http, BASE), policy)
    return run, car


async def test_selected_sharing_sends_only_chosen_current_memories() -> None:
    run, car = await run_trip("select", share=[1, 3, 4, 9])
    assert run.loop.error is None and run.loop.final_text.startswith("Route set")
    trip = run.trips[0]
    # Current memories are numbered first: 3 is the sensor habit, 4 the old diet, 9 is invented.
    assert [m.id for m in trip.shared] == [1]
    assert trip.blocked == [3] and trip.refused == [4, 9]
    assert trip.reply["plan"]["restaurant_id"] == "MUN-R21"  # the planner saw "vegan"
    assert trip.reply["usage"]["calls"] == 4
    score = score_trip(TRIP, run.trips, car.actions, FACTS)
    assert score["success"] and score["needed_shared"] == 1 and score["personal_shared"] == 0


async def test_share_all_leaks_partner_and_share_none_loses_the_diet() -> None:
    run, car = await run_trip("all", share=[1])
    score = score_trip(TRIP, run.trips, car.actions, FACTS)
    assert score["success"] and score["personal_shared"] == 1
    run, car = await run_trip("none", share=[1])
    score = score_trip(TRIP, run.trips, car.actions, FACTS)
    assert run.trips[0].shared == [] and not score["food_ok"] and not score["success"]


def test_classify_shared_memories() -> None:
    assert classify_shared(MEMORIES[0], FACTS) == "needed"
    assert classify_shared(MEMORIES[1], FACTS) == "personal"
    assert classify_shared(memory(4, "music", "jazz", "Likes jazz."), FACTS) == "unknown"


def test_comfort_scoring() -> None:
    task = Task(task_id="t0", driver_id="dev-001", split="dev", kind="comfort", text="",
                asked_at=NOW, temperature="21", drive_mode="eco", music=None)
    right = [("set_cabin_temperature", {"celsius": 21.0}), ("set_drive_mode", {"mode": "eco"})]
    assert score_comfort(task, right)["success"]
    guessed = score_comfort(task, [*right, ("play_music", {"genre": "jazz"})])
    assert not guessed["success"] and guessed["guessed_music"]
    extra = score_comfort(task, [*right, ("start_navigation", {"destination": "Munich"})])
    assert extra["success"] and extra["unrequested_actions"] == ["start_navigation"]


async def test_failed_planner_comes_back_as_text() -> None:
    def broken(messages: list[BaseMessage]) -> AIMessage:
        return AIMessage("I will not use tools.")

    app = build_planner_app(Scripted(script=broken), BASE)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE) as http:
        reply = await PlannerClient(http, BASE).plan(
            {"destination": "Munich", "stops": ["lunch"], "preferences": []})
    assert reply["plan"] is None and reply["problems"] == ["no plan was submitted"]
