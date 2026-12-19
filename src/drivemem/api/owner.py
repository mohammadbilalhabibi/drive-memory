"""The owner's own login on the server, made from settings when the API starts.

scripts/owner_account.py hashes the password on the laptop and stores only the hash (and the
username) in SSM Parameter Store; the deploy puts them into the server's settings. The
password itself is never stored anywhere.
"""

from datetime import datetime

from pwdlib import PasswordHash

from drivemem.api.accounts import MIN_PASSWORD, USERNAME, Accounts
from drivemem.api.guests import Template, copy_template
from drivemem.config import Settings
from drivemem.memory.store import MemoryStore

PREFIX = "owner-"
NEW = "new"  # OWNER_DRIVER for an account that starts with no memories
PARAMETERS = "/drivemem/env/"


def owner_parameters(username: str, password: str) -> dict[str, tuple[str, str]]:
    """The SSM parameters for the owner's login, name -> (value, type): the username and an
    Argon2 hash of the password. Raises ValueError for a bad username or a short password."""
    if not USERNAME.match(username):
        raise ValueError("username: 3-40 characters, a-z, 0-9, _ . -")
    if len(password) < MIN_PASSWORD:
        raise ValueError(f"password: at least {MIN_PASSWORD} characters")
    return {PARAMETERS + "OWNER_USERNAME": (username, "String"),
            PARAMETERS + "OWNER_PASSWORD_HASH": (PasswordHash.recommended().hash(password),
                                                 "SecureString")}


async def ensure_owner(settings: Settings, accounts: Accounts, store: MemoryStore,
                       templates: list[Template], now: datetime) -> str | None:
    """Create the owner's account, or give it the current password hash. Returns "created",
    "updated", or None when no owner is set."""
    username = settings.owner_username.strip().lower()
    password_hash = settings.owner_password_hash.get_secret_value()
    if not username or not password_hash:
        return None
    if await accounts.set_password_hash(username, password_hash):
        return "updated"
    driver_id = PREFIX + username
    if settings.owner_driver != NEW:
        if not settings.owner_driver.startswith("dev-"):
            raise ValueError("OWNER_DRIVER must be a development driver (dev-...) or 'new'")
        template = next((t for t in templates if t.driver == settings.owner_driver), None)
        if template is None:
            raise ValueError(f"OWNER_DRIVER {settings.owner_driver} is not a packaged template")
        memory = store.driver(driver_id)
        if not await memory.count_events() and not await memory.everything():
            events, records = copy_template(template, driver_id)
            await memory.add_events(events)
            await memory.import_records(records)
    await accounts.add_hashed(username, password_hash, driver_id, now)
    return "created"
