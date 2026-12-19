"""Settings, read from environment variables and .env."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    """All configuration. Secrets come only from the environment or .env."""

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env", env_file_encoding="utf-8", extra="ignore"
    )

    database_url: str = "sqlite+aiosqlite:///" + (PROJECT_ROOT / "data/memory.sqlite").as_posix()

    # "openai": any OpenAI-compatible endpoint (LLM_BASE_URL, LLM_API_KEY).
    # "bedrock": Amazon Bedrock in AWS_REGION; LLM_MODEL is a model or inference profile id.
    llm_provider: Literal["openai", "bedrock"] = "openai"
    aws_region: str = "eu-central-1"
    # AWS CLI profile on the laptop; empty on AWS (the server's role). Not called AWS_PROFILE,
    # which the AWS SDK reads by itself and which would break containers without that profile.
    llm_aws_profile: str = ""
    llm_base_url: str = "https://api.openai.com/v1"
    llm_model: str = "gpt-4o-mini"
    llm_api_key: SecretStr = SecretStr("")
    llm_timeout: float = 30.0
    llm_max_retries: int = 2
    llm_temperature: float = 0.0
    llm_max_output_tokens: int = 800
    # USD per 1M tokens for LLM_MODEL, used to report measured cost.
    llm_price_input_per_m: float = 0.15
    llm_price_cached_input_per_m: float = 0.075
    llm_price_output_per_m: float = 0.60

    # --- Web API ---
    # Signs login tokens. At least 32 random characters; the API does not start without it.
    jwt_secret: SecretStr = SecretStr("")
    jwt_minutes: int = 60
    max_message_chars: int = 500
    daily_message_limit: int = 50  # chat messages per driver per day (each costs LLM calls)
    # All drivers together: caps the model bill of a public demo per day.
    total_daily_message_limit: int = 300
    login_max_failures: int = 5  # failed logins for one username before a pause
    login_pause_seconds: int = 300
    # Demo account made by scripts/seed_demo.py from a simulated development driver.
    demo_username: str = "demo"
    demo_password: SecretStr = SecretStr("")
    demo_driver: str = "dev-000"
    # The owner's own login on the server (src/drivemem/api/owner.py). Only an Argon2 hash of
    # the password, made on the laptop by scripts/owner_account.py; created at start if
    # missing, with a copy of OWNER_DRIVER ("new": no memories). A new hash replaces the old.
    owner_username: str = ""
    owner_password_hash: SecretStr = SecretStr("")
    owner_driver: str = "dev-000"
    # Guests: temporary example drivers or new drivers (src/drivemem/api/guests.py).
    guest_hours: int = 24  # a guest and all its data are erased after this time
    guest_daily_limit: int = 100  # new guests per day, all visitors together
    guest_per_ip_daily: int = 5  # new guests per day from one IP address
    # Where the trip planner runs. Empty: inside the API process. In Docker Compose it is its
    # own service, for example http://planner:8001 (the address the API uses to reach it).
    planner_url: str = ""


@lru_cache
def get_settings() -> Settings:
    """Settings, read once."""
    return Settings()
