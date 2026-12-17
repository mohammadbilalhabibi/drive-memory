"""Login tokens (JWT) and the check that every request belongs to a logged-in driver.

The driver id is taken only from a valid token, never from the request body or URL, so one
driver cannot ask for another driver's data.
"""

import time
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from typing import Annotated

import jwt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from drivemem.config import Settings

ALGORITHM = "HS256"
ISSUER = "drive-memory"
MAX_TRACKED_NAMES = 10_000
_bearer = HTTPBearer(auto_error=False)


def check_secret(settings: Settings) -> bytes:
    """The signing key; refuses to run with a missing or short one."""
    secret = settings.jwt_secret.get_secret_value()
    if len(secret) < 32:
        raise RuntimeError("JWT_SECRET in .env must be at least 32 characters")
    return secret.encode()


def create_token(driver_id: str, settings: Settings, now: datetime | None = None,
                 minutes: int | None = None) -> str:
    """A signed token for one driver, valid for `minutes` (default `jwt_minutes`)."""
    now = now or datetime.now(UTC)
    claims = {"sub": driver_id, "iss": ISSUER, "iat": now,
              "exp": now + timedelta(minutes=minutes or settings.jwt_minutes)}
    return jwt.encode(claims, check_secret(settings), algorithm=ALGORITHM)


def read_token(token: str, settings: Settings) -> str | None:
    """The driver id of a valid token; None if it is forged, expired or malformed."""
    try:
        claims = jwt.decode(token, check_secret(settings), algorithms=[ALGORITHM],
                            issuer=ISSUER, options={"require": ["sub", "exp", "iat", "iss"]})
    except jwt.PyJWTError:
        return None
    subject = claims.get("sub")
    return subject if isinstance(subject, str) and subject else None


class LoginThrottle:
    """Pauses logins for a username after too many failures (in memory, per process)."""

    def __init__(self, max_failures: int, pause_seconds: float) -> None:
        self.max_failures = max_failures
        self.pause_seconds = pause_seconds
        self._failures: dict[str, list[float]] = defaultdict(list)

    def _recent(self, username: str, now: float) -> list[float]:
        recent = [t for t in self._failures[username] if now - t < self.pause_seconds]
        self._failures[username] = recent
        return recent

    def blocked(self, username: str, now: float | None = None) -> bool:
        """True while the username has too many recent failures."""
        return len(self._recent(username, now or time.monotonic())) >= self.max_failures

    def failed(self, username: str, now: float | None = None) -> None:
        """Record a failed login. Old entries are dropped so guessing many names cannot fill
        the memory."""
        now = now or time.monotonic()
        if len(self._failures) > MAX_TRACKED_NAMES:
            for name in list(self._failures):
                if not self._recent(name, now):
                    del self._failures[name]
        self._failures[username].append(now)

    def succeeded(self, username: str) -> None:
        """Forget the failures after a successful login."""
        self._failures.pop(username, None)


def current_driver(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> str:
    """FastAPI dependency: the driver id of the request's token, or 401."""
    driver_id = read_token(credentials.credentials, request.app.state.settings) \
        if credentials else None
    if driver_id is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "not logged in",
                            headers={"WWW-Authenticate": "Bearer"})
    return driver_id


Driver = Annotated[str, Depends(current_driver)]
