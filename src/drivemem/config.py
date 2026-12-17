"""Settings, read from environment variables and .env."""

from functools import lru_cache
from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    """All configuration. Secrets come only from the environment or .env."""

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env", env_file_encoding="utf-8", extra="ignore"
    )

    database_url: str = "sqlite+aiosqlite:///" + (PROJECT_ROOT / "data/memory.sqlite").as_posix()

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


@lru_cache
def get_settings() -> Settings:
    """Settings, read once."""
    return Settings()
