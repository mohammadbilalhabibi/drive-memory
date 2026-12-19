"""The web API and page.

    uvicorn drivemem.api.app:create_app --factory

Routes: POST /api/login, POST /api/guest, POST /api/chat, GET /api/car, GET /api/health,
POST /graphql, GET / (the web page). Everything except login, guest, health and the page needs
a login token.
"""

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from strawberry.fastapi import GraphQLRouter

from drivemem.api.auth import Driver, check_secret, create_token
from drivemem.api.chat import ChatResponse, handle_message
from drivemem.api.graphql_schema import Context, schema
from drivemem.api.guests import GuestLimitReached
from drivemem.api.services import Brains, Services, start_services
from drivemem.config import Settings, get_settings

STATIC = Path(__file__).parent / "static"
CLEAN_EVERY_SECONDS = 600
log = logging.getLogger(__name__)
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


class GuestRequest(BaseModel):
    """How a guest starts: as an example driver with 8 weeks of history, or with no memories."""

    start: Literal["example", "new"] = "example"


class ChatRequest(BaseModel):
    """One message from the driver."""

    message: str = Field(min_length=1, max_length=2000)


def _services(request: Request) -> Services:
    return request.app.state.services


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)  # stored times are naive UTC


async def _clean_guests(services: Services) -> None:
    """Erase ended guests now and then, for as long as the app runs."""
    while True:
        try:
            await services.end_guests(_now())
        except Exception:  # keep cleaning later; one failure must not stop the loop
            log.exception("erasing ended guests failed")
        await asyncio.sleep(CLEAN_EVERY_SECONDS)


def create_app(settings: Settings | None = None, brains: Brains | None = None) -> FastAPI:
    """Build the app. Tests pass their own settings and fake model-backed parts."""
    settings = settings or get_settings()
    check_secret(settings)  # fail at start, not at the first login

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        services = app.state.services = await start_services(settings, brains)
        cleaner = asyncio.create_task(_clean_guests(services))
        try:
            yield
        finally:
            cleaner.cancel()
            with suppress(asyncio.CancelledError):
                await cleaner
            await services.close()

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
        if request.url.scheme == "https":  # behind the HTTPS proxy (uvicorn --proxy-headers)
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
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

    @app.post("/api/guest")
    async def guest(request: Request, body: GuestRequest | None = None) -> Token:
        """Start a guest session, no account needed: an example driver (a temporary copy of a
        simulated driver) or a new driver with no memories."""
        services = _services(request)
        now = _now()
        client_ip = request.client.host if request.client else "unknown"
        example = (body or GuestRequest()).start == "example"
        try:
            driver_id, ends = await services.guests.create(client_ip, now, example)
        except GuestLimitReached as error:
            raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, str(error)) from None
        minutes = settings.guest_hours * 60
        return Token(access_token=create_token(driver_id, settings, now.replace(tzinfo=UTC),
                                               minutes),
                     expires_in=int((ends - now).total_seconds()))

    @app.post("/api/chat")
    async def chat(body: ChatRequest, driver: Driver, request: Request) -> ChatResponse:
        """Send a message: memories are updated, then the assistant answers or acts."""
        services = _services(request)
        text = body.message.strip()
        if not text or len(text) > settings.max_message_chars:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT,
                                f"message must be 1 to {settings.max_message_chars} characters")
        now = _now()
        refused = await services.accounts.count_message(
            driver, now.date(), settings.daily_message_limit, settings.total_daily_message_limit)
        if refused == "driver":
            raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS,
                                "daily message limit reached, try again tomorrow")
        if refused == "total":
            raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS,
                                "the demo has used its messages for today, please try again "
                                "tomorrow")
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
        return Context(driver, services.store.driver(driver), services.accounts,
                       services.guests)

    app.include_router(GraphQLRouter(schema, context_getter=graphql_context, graphql_ide=None,
                                     allow_queries_via_get=False), prefix="/graphql")

    @app.api_route("/", methods=["GET", "HEAD"], include_in_schema=False)
    async def page() -> FileResponse:
        return FileResponse(STATIC / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app
