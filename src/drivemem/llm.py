"""Chat model factory, token usage and cost."""

from dataclasses import dataclass
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_openai import ChatOpenAI

from drivemem.config import Settings


def make_llm(settings: Settings) -> BaseChatModel:
    """Create the chat model (any OpenAI-compatible endpoint)."""
    return ChatOpenAI(
        model=settings.llm_model,
        base_url=settings.llm_base_url,
        api_key=settings.llm_api_key.get_secret_value() or "missing",
        timeout=settings.llm_timeout,
        max_retries=settings.llm_max_retries,
        temperature=settings.llm_temperature,
        max_completion_tokens=settings.llm_max_output_tokens,
    )


@dataclass
class Usage:
    """Tokens used by one or more LLM calls."""

    calls: int = 0
    input_tokens: int = 0
    cached_input_tokens: int = 0
    output_tokens: int = 0

    def __add__(self, other: "Usage") -> "Usage":
        return Usage(
            self.calls + other.calls,
            self.input_tokens + other.input_tokens,
            self.cached_input_tokens + other.cached_input_tokens,
            self.output_tokens + other.output_tokens,
        )

    def cost_usd(self, settings: Settings) -> float:
        """Cost at the configured list prices."""
        uncached = self.input_tokens - self.cached_input_tokens
        return (
            uncached * settings.llm_price_input_per_m
            + self.cached_input_tokens * settings.llm_price_cached_input_per_m
            + self.output_tokens * settings.llm_price_output_per_m
        ) / 1e6

    @classmethod
    def from_message(cls, message: Any) -> "Usage":
        """Usage of one AIMessage (zero if the provider reported none)."""
        meta = getattr(message, "usage_metadata", None) or {}
        details = meta.get("input_token_details") or {}
        return cls(
            calls=1,
            input_tokens=int(meta.get("input_tokens", 0)),
            cached_input_tokens=int(details.get("cache_read", 0) or 0),
            output_tokens=int(meta.get("output_tokens", 0)),
        )
