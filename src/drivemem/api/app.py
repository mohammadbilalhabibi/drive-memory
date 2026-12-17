"""The web API and page.

    uvicorn drivemem.api.app:create_app --factory

Routes: POST /api/login, POST /api/chat, GET /api/car, GET /api/health, POST /graphql,
GET / (the web page). Everything except login, health and the page needs a login token.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from strawberry.fastapi import GraphQLRouter

from drivemem.api.auth import Driver, check_secret, create_token
from drivemem.api.chat import ChatResponse, handle_message
from drivemem.api.graphql_schema import Context, schema
from drivemem.api.services import Brains, Services, start_services
from drivemem.config import Settings, get_settings

STATIC = Path(__file__).parent / "static"
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; img-src 'self' data:; "
                               "frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
}


class LoginRequest(BaseModel):
    """Username and password."""

    username: str = Field(min_length=1, max_length=40)
    password: str = Field(min_length=1, max_length=200)


class Token(BaseModel):
    """A login token for the Authorization header ("Bearer <token>")."""

    access_token: str
    token_type: str = "bearer"
    expires_in: int


class ChatRequest(BaseModel):
    """One message from the driver."""

    message: str = Field(min_length=1, max_length=2000)


def _services(request: Request) -> Services:
    return request.app.state.services


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)  # stored times are naive UTC


def create_app(settings: Settings | None = None, brains: Brains | None = None) -> FastAPI:
    """Build the app. Tests pass their own settings and fake model-backed parts."""
    settings = settings or get_settings()
    check_secret(settings)  # fail at start, not at the first login

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.services = await start_services(settings, brains)
        try:
            yield
        finally:
            await app.state.services.close()

    app = FastAPI(title="Drive Memory", version="0.5.0", lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url="/api/openapi.json")
    app.state.settings = settings

    @app.middleware("http")
    async def security_headers(request: Request, call_next: Any) -> Any:
        response = await call_next(request)
        for name, value in SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
        if request.url.path.startswith(("/api/", "/graphql")):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.api_route("/api/health", methods=["GET", "HEAD"])
    async def health() -> dict[str, str]:
        """Liveness check."""
        return {"status": "ok"}

    @app.post("/api/login")
    async def login(body: LoginRequest, request: Request) -> Token:
        """Exchange username and password for a token."""
        services = _services(request)
        name = body.username.strip().lower()
        if services.throttle.blocked(name):
            raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS,
                                "too many failed logins, try again in a few minutes")
        driver_id = await services.accounts.check(name, body.password)
        if driver_id is None:
            services.throttle.failed(name)
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "wrong username or password")
        services.throttle.succeeded(name)
        return Token(access_token=create_token(driver_id, settings),
                     expires_in=settings.jwt_minutes * 60)

    @app.post("/api/chat")
    async def chat(body: ChatRequest, driver: Driver, request: Request) -> ChatResponse:
        """Send a message: memories are updated, then the assistant answers or acts."""
        services = _services(request)
        text = body.message.strip()
        if not text or len(text) > settings.max_message_chars:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT,
                                f"message must be 1 to {settings.max_message_chars} characters")
        now = _now()
        if not await services.accounts.count_message(driver, now.date(),
                                                     settings.daily_message_limit):
            raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS,
                                "daily message limit reached, try again tomorrow")
        return await handle_message(services, driver, text, now)

    @app.get("/api/car")
    async def car(driver: Driver, request: Request) -> dict[str, Any]:
        """The driver's simulated car."""
        state = _services(request).car(driver)
        return {"cabin_temperature": state.cabin_temperature, "drive_mode": state.drive_mode,
                "music": state.music, "navigation": state.navigation,
                "battery_percent": state.battery_percent}

    async def graphql_context(driver: Driver, request: Request) -> Context:
        services = _services(request)
        return Context(driver, services.store.driver(driver), services.accounts)

    app.include_router(GraphQLRouter(schema, context_getter=graphql_context, graphql_ide=None,
                                     allow_queries_via_get=False), prefix="/graphql")

    @app.api_route("/", methods=["GET", "HEAD"], include_in_schema=False)
    async def page() -> FileResponse:
        return FileResponse(STATIC / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app
