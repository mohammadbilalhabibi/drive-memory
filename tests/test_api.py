"""The web API with fake model-backed parts: login, driver separation, GraphQL, chat routes."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fakes import Scripted, call, tool_results
from langchain_core.messages import AIMessage, BaseMessage
from pydantic import SecretStr

from drivemem.api.app import create_app
from drivemem.api.auth import create_token
from drivemem.api.services import Brains
from drivemem.assistant.answer import Answer, Reply
from drivemem.assistant.router import Routing
from drivemem.config import Settings
from drivemem.llm import Usage
from drivemem.memory.extractor import Extraction, Operation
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
                        jwt_secret="s" * 40, daily_message_limit=4, login_max_failures=3)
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
