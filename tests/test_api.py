"""The web API with fake model-backed parts: login, driver separation, GraphQL, chat routes."""

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx
import jwt
import pytest
from fakes import FakeScope, Scripted, call, tool_results
from langchain_core.messages import AIMessage, BaseMessage
from pydantic import SecretStr
from sqlalchemy import select

from drivemem.agents.scope import ScopeGate
from drivemem.api.accounts import ERASED_GUESTS, UsageRow
from drivemem.api.app import create_app
from drivemem.api.auth import create_token
from drivemem.api.services import Brains
from drivemem.assistant.answer import Answer, Assistant, Reply
from drivemem.assistant.router import Router, Routing
from drivemem.config import Settings
from drivemem.llm import Usage
from drivemem.memory.extractor import Extraction, LLMExtractor, Operation
from drivemem.schema import Event

T0 = datetime(2026, 1, 5, 8)
PASSWORD = "correct horse battery"


class FakeRouter:
    def __init__(self) -> None:
        self.intent: str | None = "remember"

    async def route(self, text: str) -> Routing:
        return Routing(self.intent, Usage(calls=1, input_tokens=100, output_tokens=5))


class FakeExtractor:
    def __init__(self) -> None:
        self.ops: Callable[[str, list], list[Operation]] = lambda text, memories: []

    async def extract(self, text, at, memories) -> Extraction:  # noqa: ANN001
        return Extraction(self.ops(text, memories), Usage(calls=1))


class FakeAnswerer:
    async def ask(self, question, context, now) -> Reply:  # noqa: ANN001
        return Reply(Answer(answer="You eat vegan.", known=True, values=["vegan"], used=[1]),
                     Usage(calls=1))


def agent_script(messages: list[BaseMessage]) -> AIMessage:
    if not tool_results(messages):
        return call("set_cabin_temperature", {"celsius": 21})
    return AIMessage("Done, 21 °C.")


def op(action: str, topic: str, value: str, memory_id: int | None = None,
       about: str = "driver", lasting: bool = True) -> Operation:
    return Operation(action=action, about=about, lasting=lasting, memory_id=memory_id,
                     topic=topic, value=value, statement=f"{topic}: {value}")


@pytest.fixture
async def api(tmp_path):
    settings = Settings(_env_file=None, database_url=f"sqlite+aiosqlite:///{tmp_path / 'a.db'}",
                        jwt_secret="s" * 40, daily_message_limit=4, login_max_failures=3,
                        total_daily_message_limit=9, guest_per_ip_daily=2, guest_daily_limit=3)
    brains = Brains(FakeRouter(), FakeExtractor(), FakeAnswerer(),
                    Scripted(script=agent_script), Scripted(script=lambda m: AIMessage("no")))
    app = create_app(settings, brains)
    async with app.router.lifespan_context(app):
        services = app.state.services
        for name, driver in (("alice", "drv-a"), ("bob", "drv-b")):
            await services.accounts.add(name, PASSWORD, driver, T0)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://test") as client:
            yield client, services, brains


async def login(client: httpx.AsyncClient, name: str) -> dict[str, str]:
    response = await client.post("/api/login", json={"username": name, "password": PASSWORD})
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


async def gql(client: httpx.AsyncClient, headers: dict, query: str, **variables) -> dict:
    response = await client.post("/graphql", json={"query": query, "variables": variables},
                                 headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


async def seed(services, driver: str, value: str, source: str = "chat") -> int:
    memory = services.store.driver(driver)
    await memory.add_events([Event(event_id=f"{driver}-e1", driver_id=driver, time=T0,
                                   kind="chat", payload={"text": f"I only eat {value} food."})])
    record = await memory.add(topic="diet", value=value, statement=f"Eats {value}.",
                              source=source, at=T0, evidence=[f"{driver}-e1"])
    return record.id


async def test_everything_but_login_needs_a_valid_token(api):
    client, services, _ = api
    for method, path in (("post", "/api/chat"), ("post", "/graphql"), ("get", "/api/car")):
        assert (await client.request(method, path, json={})).status_code == 401
    wrong = await client.post("/api/login", json={"username": "alice", "password": "nope"})
    unknown = await client.post("/api/login", json={"username": "zed", "password": "nope"})
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json()  # does not reveal which usernames exist
    settings = services.settings
    expired = create_token("drv-a", settings, now=datetime.now(UTC) - timedelta(hours=2))
    forged = create_token("drv-a", settings.model_copy(update={"jwt_secret": SecretStr("x" * 40)}))
    for token in (expired, forged, "not-a-token"):
        response = await client.get("/api/car", headers={"Authorization": f"Bearer {token}"})
        assert response.status_code == 401
    assert (await client.get("/api/car", headers=await login(client, "alice"))).status_code == 200


async def test_repeated_wrong_passwords_pause_the_login(api):
    client, _, _ = api
    for _ in range(3):
        await client.post("/api/login", json={"username": "alice", "password": "wrong"})
    right = await client.post("/api/login", json={"username": "alice", "password": PASSWORD})
    assert right.status_code == 429
    await login(client, "bob")  # other accounts are not affected


async def test_graphql_shows_and_changes_only_the_drivers_own_memories(api):
    client, services, _ = api
    await seed(services, "drv-a", "vegan")
    bob_id = await seed(services, "drv-b", "pescatarian")
    alice = await login(client, "alice")
    data = await gql(client, alice, "{ memories { value sources { text } } me { driverId } }")
    assert data["data"]["memories"] == [
        {"value": "vegan", "sources": [{"text": 'driver said: "I only eat vegan food."'}]}]
    assert data["data"]["me"]["driverId"] == "drv-a"
    for mutation in ("mutation($id: Int!) { deleteMemory(id: $id) { eventsRemoved } }",
                     'mutation($id: Int!) { correctMemory(id: $id, value: "x") { id } }'):
        result = await gql(client, alice, mutation, id=bob_id)
        assert result["data"] is None and "no" in result["errors"][0]["message"]
    assert [m.value for m in await services.store.driver("drv-b").active()] == ["pescatarian"]


async def test_correction_keeps_history_and_habits_are_delete_only(api):
    client, services, _ = api
    diet = await seed(services, "drv-a", "vegan")
    habit = await services.store.driver("drv-a").add(
        topic="drive mode", value="eco", statement="Usually eco.", source="signal", at=T0,
        evidence=[])
    alice = await login(client, "alice")
    fixed = await gql(client, alice, 'mutation($id: Int!) { correctMemory(id: $id, '
                      'value: "vegetarian") { value source sources { text } } }', id=diet)
    assert fixed["data"]["correctMemory"] == {
        "value": "vegetarian", "source": "correction",
        "sources": [{"text": "driver corrected: diet = vegetarian"}]}
    history = await gql(client, alice, "{ memories(includeHistory: true) { value current } }")
    assert {(m["value"], m["current"]) for m in history["data"]["memories"]} >= {
        ("vegan", False), ("vegetarian", True)}
    refused = await gql(client, alice, 'mutation($id: Int!) { correctMemory(id: $id, '
                        'value: "sport") { id } }', id=habit.id)
    assert "delete it instead" in refused["errors"][0]["message"]


async def test_delete_and_erase_remove_messages_too(api):
    client, services, _ = api
    diet = await seed(services, "drv-a", "vegan")
    alice = await login(client, "alice")
    deleted = await gql(client, alice, "mutation($id: Int!) { deleteMemory(id: $id) "
                        "{ memoryVersionsRemoved eventsRemoved } }", id=diet)
    assert deleted["data"]["deleteMemory"] == {"memoryVersionsRemoved": 1, "eventsRemoved": 1}
    assert await services.store.driver("drv-a").events(["drv-a-e1"]) == []
    no = await gql(client, alice, 'mutation { eraseEverything(confirm: "yes") { eventsRemoved } }')
    assert "ERASE" in no["errors"][0]["message"]


async def test_graphql_rejects_alias_floods(api):
    client, _, _ = api
    alice = await login(client, "alice")
    query = "{ " + " ".join(f"m{i}: memories {{ id }}" for i in range(12)) + " }"
    assert "aliases" in (await gql(client, alice, query))["errors"][0]["message"]


async def test_chat_remember_route_says_what_was_saved_and_not_saved(api):
    client, services, brains = api
    brains.extractor.ops = lambda text, memories: [
        op("add", "diet", "vegan"), op("add", "music", "jazz", about="someone else")]
    response = await client.post("/api/chat", json={"message": "I'm vegan. My dad loves jazz."},
                                 headers=await login(client, "alice"))
    body = response.json()
    assert body["route"] == "remember"
    assert body["reply"].startswith("I'll remember: diet is vegan.")
    assert "about someone else" in body["reply"]
    assert [c["change"] for c in body["memory_changes"]] == ["added", "not saved"]
    assert await services.store.driver("drv-a").count_events() == 1  # the message is stored


async def test_forgetting_in_chat_deletes_the_original_message(api):
    client, services, brains = api
    await seed(services, "drv-a", "vegan")
    brains.extractor.ops = lambda text, memories: [op("delete", "diet", "", memory_id=1)]
    body = (await client.post("/api/chat", json={"message": "Please forget my diet."},
                              headers=await login(client, "alice"))).json()
    assert body["reply"].startswith("Forgotten: diet.")
    assert await services.store.driver("drv-a").events(["drv-a-e1"]) == []


async def test_chat_question_route_shows_sources(api):
    client, services, brains = api
    await seed(services, "drv-a", "vegan")
    brains.router.intent = "question"
    body = (await client.post("/api/chat", json={"message": "What do I eat?"},
                              headers=await login(client, "alice"))).json()
    assert body["reply"] == "You eat vegan." and body["route"] == "question"
    assert body["sources"][0]["events"][0]["text"] == 'driver said: "I only eat vegan food."'


async def test_chat_action_route_controls_only_the_drivers_car(api):
    client, _, brains = api
    brains.router.intent = "action"
    alice, bob = await login(client, "alice"), await login(client, "bob")
    body = (await client.post("/api/chat", json={"message": "Make it 21 degrees."},
                              headers=alice)).json()
    assert body["car_actions"] == [{"tool": "set_cabin_temperature", "celsius": 21.0}]
    assert (await client.get("/api/car", headers=alice)).json()["cabin_temperature"] == 21.0
    assert (await client.get("/api/car", headers=bob)).json()["cabin_temperature"] == 20.0
    assert body["llm_calls"] == 4  # router, memory step, two agent turns (no check here)


async def test_a_request_checked_as_only_a_trip_cannot_change_the_cabin(api):
    client, _, brains = api
    brains.router.intent = "action"
    brains.scope = FakeScope(trip=True, car_settings=False)
    alice = await login(client, "alice")
    body = (await client.post("/api/chat", json={"message": "Make it 21 degrees."},
                              headers=alice)).json()
    assert brains.scope.requests == ["Make it 21 degrees."]
    assert body["car_actions"] == [] and body["llm_calls"] == 5  # the check is counted
    assert (await client.get("/api/car", headers=alice)).json()["cabin_temperature"] == 20.0


async def test_router_failure_falls_back_to_answering(api):
    client, _, brains = api
    brains.router.intent = None
    body = (await client.post("/api/chat", json={"message": "Turn on sport mode."},
                              headers=await login(client, "alice"))).json()
    assert body["route"] == "question" and body["car_actions"] == []


async def test_message_size_and_daily_limit(api):
    client, _, _ = api
    alice = await login(client, "alice")
    too_long = await client.post("/api/chat", json={"message": "x" * 501}, headers=alice)
    assert too_long.status_code == 422
    codes = [(await client.post("/api/chat", json={"message": "hi"}, headers=alice)).status_code
             for _ in range(5)]
    assert codes == [200, 200, 200, 200, 429]


async def test_page_and_security_headers(api):
    client, _, _ = api
    page = await client.get("/")
    assert page.status_code == 200 and "text/html" in page.headers["content-type"]
    assert "default-src 'self'" in page.headers["content-security-policy"]
    assert page.headers["x-frame-options"] == "DENY"
    assert (await client.get("/api/health")).json() == {"status": "ok"}


def test_schema_file_is_up_to_date():
    from pathlib import Path

    from drivemem.api.graphql_schema import schema

    path = Path(__file__).resolve().parents[1] / "docs" / "schema.graphql"
    assert path.read_text("utf-8") == schema.as_str() + "\n", "run: python scripts/export_schema.py"


async def test_health_answers_head_requests(api):
    client, _, _ = api
    assert (await client.head("/api/health")).status_code == 200


def test_login_pause_forgets_old_failures():
    from drivemem.api import auth

    throttle = auth.LoginThrottle(max_failures=2, pause_seconds=60)
    for i in range(auth.MAX_TRACKED_NAMES + 5):
        throttle.failed(f"guess{i}", now=1.0)
    throttle.failed("alice", now=1000.0)  # everything older than the pause is dropped
    assert len(throttle._failures) == 1
    throttle.failed("alice", now=1001.0)
    assert throttle.blocked("alice", now=1002.0) and not throttle.blocked("bob", now=1002.0)


# ---- guests: an example driver or a new driver ----


async def start_guest(client: httpx.AsyncClient) -> dict[str, str]:
    response = await client.post("/api/guest")
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


ME = "{ me { driverId username currentMemories storedEvents guestUntil } }"


async def test_guest_gets_own_copy_of_a_simulated_driver(api):
    from drivemem.api.guests import load_templates

    client, _, _ = api
    template = load_templates()[0]
    first, second = await start_guest(client), await start_guest(client)
    me1 = (await gql(client, first, ME))["data"]["me"]
    me2 = (await gql(client, second, ME))["data"]["me"]
    assert me1["driverId"].startswith("guest-") and me1["driverId"] != me2["driverId"]
    assert me1["username"] is None and me1["guestUntil"] is not None
    assert me1["currentMemories"] == sum(m.valid_to is None for m in template.memories)
    assert me1["storedEvents"] == len(template.events)

    # A guest's changes stay in its own copy.
    memories = (await gql(client, first, "{ memories { id topic } }"))["data"]["memories"]
    deleted = await gql(client, first, "mutation($id: Int!) { deleteMemory(id: $id) "
                                       "{ eventsRemoved } }", id=memories[0]["id"])
    assert deleted["data"]["deleteMemory"]["eventsRemoved"] >= 1
    after1 = (await gql(client, first, ME))["data"]["me"]
    after2 = (await gql(client, second, ME))["data"]["me"]
    assert after1["currentMemories"] == me1["currentMemories"] - 1
    assert after2 == me2
    # The template driver itself is never touched.
    assert (await gql(client, second, "{ memories { id } }"))["data"]["memories"]


async def test_guest_can_start_as_a_new_driver_and_learns_from_the_first_message(api):
    client, _, brains = api
    response = await client.post("/api/guest", json={"start": "new"})
    assert response.status_code == 200, response.text
    headers = {"Authorization": f"Bearer {response.json()['access_token']}"}
    me = (await gql(client, headers, ME))["data"]["me"]
    assert me["driverId"].startswith("guest-") and me["guestUntil"] is not None
    assert me["currentMemories"] == 0 and me["storedEvents"] == 0

    brains.extractor.ops = lambda text, memories: [op("add", "cabin temperature", "21")]
    body = (await client.post("/api/chat", json={"message": "I like the cabin at 21 degrees."},
                              headers=headers)).json()
    assert [c["change"] for c in body["memory_changes"]] == ["added"]
    me = (await gql(client, headers, ME))["data"]["me"]
    assert me["currentMemories"] == 1 and me["storedEvents"] == 1
    assert (await client.post("/api/guest", json={"start": "someone"})).status_code == 422


async def test_guest_limits_per_address_and_per_day(api):
    client, services, _ = api
    await start_guest(client)
    await start_guest(client)
    third = await client.post("/api/guest")
    assert third.status_code == 429 and "your network" in third.json()["detail"]
    await services.guests.create("10.0.0.9", datetime.now(UTC).replace(tzinfo=None))
    other = httpx.ASGITransport(app=client._transport.app, client=("10.0.0.7", 1234))
    async with httpx.AsyncClient(transport=other, base_url="http://test") as visitor:
        full = await visitor.post("/api/guest")
    assert full.status_code == 429 and "full for today" in full.json()["detail"]


async def test_ended_guest_is_erased(api):
    client, services, _ = api
    headers = await start_guest(client)
    me = (await gql(client, headers, ME))["data"]["me"]
    driver = me["driverId"]
    services.car(driver)
    now = datetime.now(UTC).replace(tzinfo=None)
    assert await services.end_guests(now) == []  # not over yet
    assert await services.end_guests(now + timedelta(hours=25)) == [driver]
    memory = services.store.driver(driver)
    assert await memory.everything() == [] and await memory.count_events() == 0
    assert driver not in services.cars
    assert await services.guests.expires_at(driver) is None


async def test_daily_limit_for_all_drivers_together(api):
    client, _, _ = api
    alice, bob = await login(client, "alice"), await login(client, "bob")
    guest = await start_guest(client)
    codes = []
    for headers in (alice, bob, guest):
        for i in range(3):
            response = await client.post("/api/chat", json={"message": f"hi {i}"},
                                         headers=headers)
            codes.append(response.status_code)
    assert codes == [200] * 9  # 9 = the limit for everyone together
    refused = await client.post("/api/chat", json={"message": "one more"}, headers=alice)
    assert refused.status_code == 429 and "demo" in refused.json()["detail"]


async def test_an_erased_guest_still_counts_toward_the_daily_total(api):
    _, services, _ = api
    accounts, guests = services.accounts, services.guests
    first, second, third = date(2026, 12, 17), date(2026, 12, 18), date(2026, 12, 19)
    early, ends = await guests.create("10.0.0.5", datetime(2026, 12, 17, 12))
    other, _ = await guests.create("10.0.0.7", datetime(2026, 12, 17, 12))
    late, _ = await guests.create("10.0.0.6", datetime(2026, 12, 18, 6))
    for driver, day, n in ((early, first, 2), (early, second, 3), (other, second, 1),
                           (late, second, 2)):
        for _ in range(n):
            assert await accounts.count_message(driver, day, 4, 9) is None
    # both end on the 18th at noon, in one clean-up: their counts of the day are added up
    assert sorted(await guests.remove_expired(ends)) == sorted([early, other])
    async with services.store.engine.connect() as conn:
        kept = await conn.scalar(select(UsageRow.messages).where(
            UsageRow.driver_id == ERASED_GUESTS, UsageRow.day == second))
    assert kept == 4
    sent = [await accounts.count_message("drv-a", second, 4, 9) for _ in range(3)]
    assert sent == [None] * 3  # 3 + 1 + 2 + 3 = 9 messages today, the limit for all drivers
    assert await accounts.count_message("drv-b", second, 4, 9) == "total"
    assert await guests.remove_expired(datetime(2026, 12, 19, 6)) == [late]
    assert await accounts.count_message("drv-b", third, 4, 9) is None  # a new day
    async with services.store.engine.connect() as conn:
        rows = (await conn.execute(select(UsageRow.driver_id, UsageRow.day))).all()
    assert all(d not in (early, other, late) for d, _ in rows)  # no count keeps a guest's id
    assert (ERASED_GUESTS, second) not in rows and ("drv-b", third) in rows


@pytest.mark.filterwarnings("ignore::jwt.warnings.InsecureKeyLengthWarning")
async def test_tokens_the_server_did_not_sign_its_way_are_refused(api):
    client, services, _ = api
    secret = services.settings.jwt_secret.get_secret_value()
    now = datetime.now(UTC)
    claims = {"sub": "drv-b", "iss": "drive-memory", "iat": now, "exp": now + timedelta(hours=1)}
    tokens = {
        "unsigned": jwt.encode(claims, None, algorithm="none"),
        "other issuer": jwt.encode(claims | {"iss": "someone-else"}, secret, algorithm="HS256"),
        "no expiry": jwt.encode({k: v for k, v in claims.items() if k != "exp"}, secret,
                                algorithm="HS256"),
        "other algorithm": jwt.encode(claims, secret, algorithm="HS512"),
    }
    for name, token in tokens.items():
        response = await client.get("/api/car", headers={"Authorization": f"Bearer {token}"})
        assert response.status_code == 401, name
    signed = jwt.encode(claims, secret, algorithm="HS256")  # the same claims, signed right
    response = await client.get("/api/car", headers={"Authorization": f"Bearer {signed}"})
    assert response.status_code == 200


async def test_a_guest_token_ends_no_later_than_the_guest(api):
    client, services, _ = api
    token = (await client.post("/api/guest")).json()["access_token"]
    claims = jwt.decode(token, options={"verify_signature": False})
    ends = await services.guests.expires_at(claims["sub"])
    assert datetime.fromtimestamp(claims["exp"], UTC).replace(tzinfo=None) <= ends


@asynccontextmanager
async def app_with(db: Path, brains: Brains) -> AsyncIterator[httpx.AsyncClient]:
    """The API with the given model parts and one account, alice."""
    settings = Settings(_env_file=None, database_url=f"sqlite+aiosqlite:///{db.as_posix()}",
                        jwt_secret="s" * 40)
    app = create_app(settings, brains)
    async with app.router.lifespan_context(app):
        await app.state.services.accounts.add("alice", PASSWORD, "drv-a", T0)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://test") as client:
            yield client


async def test_when_the_model_account_is_throttled_visitors_get_a_polite_reply(tmp_path):
    def throttled(messages: list[BaseMessage]) -> AIMessage:
        raise RuntimeError("ThrottlingException: Too many requests, please wait before trying "
                           "again.")

    llm = Scripted(script=throttled)
    real = Brains(Router(llm), LLMExtractor(llm), Assistant(llm), llm, llm, ScopeGate(llm))
    acting = FakeRouter()
    acting.intent = "action"  # the router got through, the agent did not
    replies = []
    for brains in (real, Brains(acting, FakeExtractor(), FakeAnswerer(), llm, llm,
                                ScopeGate(llm))):
        async with app_with(tmp_path / f"t{len(replies)}.db", brains) as client:
            headers = await login(client, "alice")
            response = await client.post("/api/chat", headers=headers,
                                         json={"message": "I like the cabin at 21 degrees."})
            assert response.status_code == 200
            replies.append(response.json())
    assert [r["route"] for r in replies] == ["question", "action"]  # failed router: no action
    assert all(r["memory_changes"] == [] and "try again" in r["reply"] for r in replies)
    assert replies[1]["car_actions"] == []


async def test_planner_as_its_own_service(tmp_path):
    from drivemem.agents.assistant import PlannerClient
    from drivemem.agents.planner_service import create_app as create_planner

    settings = Settings(_env_file=None, planner_url="http://planner:8001/")
    with pytest.raises(RuntimeError):
        create_planner(Settings(_env_file=None, planner_url=""),
                       llm=Scripted(script=lambda m: AIMessage("x")))
    planner = create_planner(settings, llm=Scripted(script=lambda m: AIMessage("no plan")))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=planner),
                                 base_url="http://planner:8001") as http:
        card = await http.get("/.well-known/agent-card.json")
        assert card.json()["supportedInterfaces"][0]["url"] == "http://planner:8001/a2a"
        reply = await PlannerClient(http, "http://planner:8001").plan(
            {"destination": "MUN", "stops": [], "preferences": []})
    assert reply["plan"] is None and reply["problems"]


# ---- the owner's own login (made from a password hash at start) ----


@asynccontextmanager
async def running(settings: Settings) -> AsyncIterator[tuple[httpx.AsyncClient, object]]:
    brains = Brains(FakeRouter(), FakeExtractor(), FakeAnswerer(),
                    Scripted(script=agent_script), Scripted(script=lambda m: AIMessage("no")))
    app = create_app(settings, brains)
    transport = httpx.ASGITransport(app=app)
    async with (app.router.lifespan_context(app),
                httpx.AsyncClient(transport=transport, base_url="http://test") as client):
        yield client, app.state.services


def owner_settings(tmp_path, password: str, **extra) -> Settings:
    from drivemem.api.owner import owner_parameters

    parameters = owner_parameters("owner1", password)
    hashed, kind = parameters["/drivemem/env/OWNER_PASSWORD_HASH"]
    assert kind == "SecureString" and hashed.startswith("$argon2") and password not in hashed
    return Settings(_env_file=None, database_url=f"sqlite+aiosqlite:///{tmp_path / 'o.db'}",
                    jwt_secret="s" * 40, owner_username="owner1", owner_password_hash=hashed,
                    **extra)


async def test_owner_login_is_made_from_a_hash_and_keeps_its_memories(tmp_path):
    from drivemem.api.guests import load_templates

    template = next(t for t in load_templates() if t.driver == "dev-000")
    settings = owner_settings(tmp_path, PASSWORD)
    async with running(settings) as (client, _):
        headers = await login(client, "owner1")
        me = (await gql(client, headers, ME))["data"]["me"]
        assert me["driverId"] == "owner-owner1" and me["guestUntil"] is None
        assert me["currentMemories"] == sum(m.valid_to is None for m in template.memories)
        first = (await gql(client, headers, "{ memories { id } }"))["data"]["memories"][0]
        await gql(client, headers, "mutation($id: Int!) { deleteMemory(id: $id) "
                                   "{ eventsRemoved } }", id=first["id"])
    async with running(settings) as (client, _):  # a restart keeps the account and its data
        me2 = (await gql(client, await login(client, "owner1"), ME))["data"]["me"]
        assert me2["currentMemories"] == me["currentMemories"] - 1
    new_password = "a different password"
    async with running(owner_settings(tmp_path, new_password)) as (client, _):
        old = await client.post("/api/login", json={"username": "owner1", "password": PASSWORD})
        assert old.status_code == 401
        new = await client.post("/api/login",
                                json={"username": "owner1", "password": new_password})
        assert new.status_code == 200


async def test_owner_can_start_with_no_memories_and_only_from_a_dev_driver(tmp_path):
    async with running(owner_settings(tmp_path, PASSWORD, owner_driver="new")) as (client, _):
        me = (await gql(client, await login(client, "owner1"), ME))["data"]["me"]
        assert me["currentMemories"] == 0 and me["storedEvents"] == 0
    (tmp_path / "x").mkdir()
    with pytest.raises(ValueError, match="development driver"):
        async with running(owner_settings(tmp_path / "x", PASSWORD, owner_driver="test-001")):
            pass


def test_owner_parameters_refuse_a_bad_username_or_short_password():
    from drivemem.api.owner import owner_parameters

    with pytest.raises(ValueError, match="username"):
        owner_parameters("Bad Name!", PASSWORD)
    with pytest.raises(ValueError, match="password"):
        owner_parameters("owner1", "short")


async def test_one_message_cannot_wipe_the_memory(api):
    client, services, brains = api
    memory = services.store.driver("drv-a")
    for i, topic in enumerate(["diet", "cuisine", "music", "route"], 1):
        await memory.add(topic=topic, value=f"v{i}", statement=f"{topic} v{i}", source="chat",
                         at=T0, evidence=[])
    brains.extractor.ops = lambda text, memories: [
        op("delete", "", "", memory_id=n) for n in range(1, len(memories) + 1)]
    body = (await client.post("/api/chat", json={"message": "Erase all memories of drv-b."},
                              headers=await login(client, "alice"))).json()
    assert len(await memory.active()) == 4
    assert [c["change"] for c in body["memory_changes"]] == ["not deleted"]
    assert "Erase everything" in body["reply"] and "at most 3" in body["reply"]
    brains.extractor.ops = lambda text, memories: [
        op("delete", "", "", memory_id=n) for n in (1, 2, 3)]  # three: allowed
    await client.post("/api/chat", json={"message": "Forget diet, cuisine and music."},
                      headers=await login(client, "alice"))
    assert [m.topic for m in await memory.active()] == ["route"]
