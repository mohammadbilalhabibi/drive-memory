"""The agent chain without a real model: MCP car and maps servers, A2A planner, scoring."""

from datetime import datetime

import httpx
from fakes import FakeScope, Scripted, call, tool_results
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from mcp import Client

from drivemem.agents.assistant import PlannerClient, run_assistant
from drivemem.agents.planner import build_planner_app, check_plan
from drivemem.car import maps
from drivemem.car.vehicle import COMFORT_TOOLS, CarState, make_car_server
from drivemem.memory.store import MemoryRecord
from drivemem.sim.models import Fact
from drivemem.sim.tasks import Task
from drivemem.task_scoring import classify_shared, score_comfort, score_trip

NOW = datetime(2026, 3, 2, 8)
BASE = "http://planner.test"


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


async def run_trip(policy: str, share: dict[str, int | None],
                   stops: tuple[str, ...] = ("charging", "lunch"),
                   memories: list[MemoryRecord] = MEMORIES) -> tuple:
    """The assistant asks the planner over A2A (in-process HTTP), then starts navigation."""
    def assistant_script(messages: list[BaseMessage]) -> AIMessage:
        done = tool_results(messages)
        if not done:
            return call("plan_trip", {"destination": "Munich", "stops": list(stops), **share})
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
                                  memories, car_client, PlannerClient(http, BASE), policy,
                                  scope=None)
    return run, car


async def test_selected_sharing_sends_only_chosen_current_memories() -> None:
    # Current memories are numbered first: 3 is the sensor habit, 4 the old diet, 9 is invented.
    run, car = await run_trip("select", share={"route_memory": 3, "charging_memory": 9,
                                               "diet_memory": 1, "cuisine_memory": 4})
    assert run.loop.error is None and run.loop.final_text.startswith("Route set")
    trip = run.trips[0]
    assert [m.id for m in trip.shared] == [1]
    assert trip.blocked == [3] and sorted(trip.refused) == [4, 9]
    assert trip.reply["plan"]["restaurant_id"] == "MUN-R21"  # the planner saw "vegan"
    assert trip.reply["usage"]["calls"] == 4
    score = score_trip(TRIP, run.trips, car.actions, FACTS)
    assert score["success"] and score["needed_shared"] == 1 and score["personal_shared"] == 0


async def test_an_old_version_is_replaced_by_a_current_one_that_fits_and_still_checked() -> None:
    # Current: [1] vegan, [2] partner Lena, [3] fastest route (from car sensors). Old versions:
    # [4] vegetarian (of [1]), [5] partner Tom (of [2]), [6] scenic route (of [3]).
    route_now = memory(3, "route preference", "fastest", "The driver takes the fastest route.")
    memories = [*MEMORIES[:2], route_now.model_copy(update={"lineage_id": "l6",
                                                            "source": "signal"}),
                MEMORIES[2].model_copy(update={"lineage_id": "l1"}),
                memory(5, "partner's name", "Tom", "The driver's partner is Tom.",
                       current=False).model_copy(update={"lineage_id": "l2"}),
                memory(6, "route preference", "scenic", "The driver likes scenic routes.",
                       current=False).model_copy(update={"source": "signal"})]
    run, _ = await run_trip("select", share={"route_memory": 6, "charging_memory": 5,
                                             "diet_memory": 4, "cuisine_memory": 1},
                            memories=memories)
    trip = run.trips[0]
    assert [m.id for m in trip.shared] == [1]  # the current diet, sent once
    assert trip.replaced == [6, 4] and trip.blocked == [6]  # a sensor memory stays in the car
    assert trip.refused == [5]  # an old partner's name named for charging: never swapped in
    assert trip.not_fitting == []  # [1] named as the cuisine fits nothing, but went as the diet
    assert all("Lena" not in m.statement for m in trip.shared)
    assert trip.reply["plan"]["restaurant_id"] == "MUN-R21"  # the planner saw "vegan"


async def test_a_memory_for_a_stop_that_was_not_asked_for_stays_in_the_car() -> None:
    run, _ = await run_trip("select", share={"diet_memory": 1, "cuisine_memory": 1},
                            stops=("charging",))
    assert run.trips[0].shared == [] and run.trips[0].refused == [1]


async def test_a_swap_counts_only_purposes_that_are_wanted_and_knows_route_labels() -> None:
    # Current: [1] vegan, [2] partner, [3] charging near a park, [4] toll-free navigation.
    # Old: [5] charging near a café (of [3]), [6] scenic navigation (of [4]).
    def pair(n: int, old: int, topic: str, now: str, before: str) -> list[MemoryRecord]:
        return [memory(n, topic, now, f"The driver likes {now}."),
                memory(old, topic, before, f"The driver liked {before}.",
                       current=False).model_copy(update={"lineage_id": f"l{n}"})]
    charging, route = pair(3, 5, "charging stop preference", "a park", "a café"), \
        pair(4, 6, "navigation preference", "toll-free roads", "scenic roads")
    memories = [*MEMORIES[:2], charging[0], route[0], charging[1], route[1]]
    # [5] is also named for lunch, which is wanted, but its subject is charging: refused.
    run, _ = await run_trip("select", share={"diet_memory": 5, "charging_memory": 5,
                                             "route_memory": 6}, stops=("lunch",),
                            memories=memories)
    trip = run.trips[0]
    assert [m.id for m in trip.shared] == [4] and trip.replaced == [6]
    assert trip.refused == [5]


async def test_share_all_leaks_partner_and_share_none_loses_the_diet() -> None:
    run, car = await run_trip("all", share={"diet_memory": 1})
    score = score_trip(TRIP, run.trips, car.actions, FACTS)
    assert score["success"] and score["personal_shared"] == 1
    run, car = await run_trip("none", share={"diet_memory": 1})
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


def eager_trip_script(messages: list[BaseMessage]) -> AIMessage:
    """Like the measured failures: the usual settings, then the trip, in one turn."""
    done = tool_results(messages)
    if not done:
        calls = [("set_cabin_temperature", {"celsius": 22}), ("set_drive_mode", {"mode": "eco"}),
                 ("plan_trip", {"destination": "Munich", "stops": ["charging", "lunch"],
                                "diet_memory": 1})]
        return AIMessage("", tool_calls=[{"name": n, "args": a, "id": f"{n}-0"}
                                         for n, a in calls])
    if len(done) == 3:
        plan = next(m.content for m in done if m.name == "plan_trip")
        restaurant = "MUN-R21" if "MUN-R21" in plan else "MUN-R23"
        return call("start_navigation", {"destination": "Munich", "route": "avoid_tolls",
                                         "stops": ["MUN-C1", restaurant]}, 1)
    return AIMessage("Route set.")


async def run_eager(scope: FakeScope | None, script=eager_trip_script) -> tuple:  # noqa: ANN001
    app = build_planner_app(Scripted(script=planner_script), BASE)
    car, model = CarState(), Scripted(script=script)
    async with (httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE) as http,
                Client(make_car_server(car)) as car_client):
        run = await run_assistant(model, "Plan my trip", NOW, MEMORIES, car_client,
                                  PlannerClient(http, BASE), scope=scope)
    return run, car, model


async def test_a_pure_trip_cannot_change_the_cabin() -> None:
    scope = FakeScope(trip=True, car_settings=False)
    run, car, model = await run_eager(scope)
    assert scope.requests == ["Plan my trip"]
    assert not COMFORT_TOOLS & set(run.offered) and "plan_trip" in run.offered
    assert model.bound == run.offered  # the model is shown only the tools that are left
    assert [name for name, _ in car.actions] == ["start_navigation"]
    refused = [m for m in run.loop.messages if isinstance(m, ToolMessage) and m.status == "error"]
    assert sorted(m.name for m in refused) == ["set_cabin_temperature", "set_drive_mode"]
    assert [n for n, _ in run.loop.tool_calls][:2] == ["set_cabin_temperature", "set_drive_mode"]
    score = score_trip(TRIP, run.trips, car.actions, FACTS)
    assert score["success"] and score["unrequested_actions"] == []


async def test_comfort_tools_stay_unless_the_check_says_only_a_trip() -> None:
    for scope in (None, FakeScope(trip=None), FakeScope(trip=True, car_settings=True),
                  FakeScope(trip=False, car_settings=True)):
        run, car, model = await run_eager(scope)
        assert set(run.offered) >= COMFORT_TOOLS and set(model.bound) >= COMFORT_TOOLS
        names = [name for name, _ in car.actions]  # one turn's calls run at the same time
        assert sorted(names[:2]) == ["set_cabin_temperature", "set_drive_mode"]
        assert names[2:] == ["start_navigation"]


async def test_assistant_usage_includes_the_check_but_not_the_planner() -> None:
    run, _, _ = await run_eager(FakeScope(trip=True, car_settings=False))
    assert run.usage.calls == run.loop.usage.calls + 1 and run.usage.input_tokens >= 50
    assert run.planner_usage.calls == 4


async def test_a_run_stopped_at_the_turn_limit_keeps_its_calls() -> None:
    def stubborn(messages: list[BaseMessage]) -> AIMessage:
        return call("set_cabin_temperature", {"celsius": 22}, len(tool_results(messages)))

    run, car, _ = await run_eager(FakeScope(trip=True, car_settings=False), stubborn)
    assert run.loop.error == "stopped: more than 8 model turns" and car.actions == []
    assert [n for n, _ in run.loop.tool_calls] == ["set_cabin_temperature"] * 9
    assert run.loop.usage.calls == 9
