"""Chat model factory, structured output, token usage and cost."""

import asyncio
import hashlib
import json
import threading
import time
from contextvars import ContextVar, Token
from dataclasses import dataclass
from typing import Any

from botocore.config import Config
from langchain_aws import ChatBedrockConverse
from langchain_core.language_models import BaseChatModel
from langchain_core.rate_limiters import BaseRateLimiter
from langchain_core.runnables import Runnable
from langchain_openai import ChatOpenAI
from pydantic import BaseModel

from drivemem.config import Settings

# Bedrock compiles a JSON schema into a grammar on first use, which can take over a minute.
BEDROCK_MIN_READ_TIMEOUT = 120.0


def make_llm(settings: Settings, calls_per_minute: float = 0) -> BaseChatModel:
    """Create the chat model: an OpenAI-compatible endpoint, or Amazon Bedrock (Converse API).
    Bedrock uses the AWS login of the machine: a profile on the laptop, the server's IAM role
    on AWS; no key is stored. `calls_per_minute` > 0 spaces out the calls (see Pacer)."""
    pacer = Pacer(calls_per_minute) if calls_per_minute > 0 else None
    if settings.llm_provider == "bedrock":
        return ChatBedrockConverse(
            model=settings.llm_model,
            region_name=settings.aws_region,
            credentials_profile_name=settings.llm_aws_profile or None,
            temperature=settings.llm_temperature,
            max_tokens=settings.llm_max_output_tokens,
            config=Config(connect_timeout=10,
                          read_timeout=max(settings.llm_timeout, BEDROCK_MIN_READ_TIMEOUT),
                          retries={"max_attempts": settings.llm_max_retries + 1,
                                   "mode": "standard"}),
            rate_limiter=pacer,
        )
    return ChatOpenAI(
        model=settings.llm_model,
        base_url=settings.llm_base_url,
        api_key=settings.llm_api_key.get_secret_value() or "missing",
        timeout=settings.llm_timeout,
        max_retries=settings.llm_max_retries,
        temperature=settings.llm_temperature,
        max_completion_tokens=settings.llm_max_output_tokens,
        rate_limiter=pacer,
    )


def check_llm_settings(settings: Settings) -> None:
    """Stop early when the configured provider cannot work (OpenAI needs a key; Bedrock uses
    the AWS login instead)."""
    if settings.llm_provider == "openai" and not settings.llm_api_key.get_secret_value():
        raise SystemExit("LLM_API_KEY is missing in .env")


_open_clocks: ContextVar[tuple["Stopwatch", ...]] = ContextVar("drivemem_clocks", default=())


class Stopwatch:
    """Measures the time of model calls, leaving out time spent waiting for a Pacer.

    Use it as `with Stopwatch() as clock: ...`, then read `clock.seconds()`."""

    def __init__(self) -> None:
        self.waited = 0.0
        self._start = self._end = 0.0
        self._token: Token | None = None

    def __enter__(self) -> "Stopwatch":
        self._start = time.perf_counter()
        self._token = _open_clocks.set((*_open_clocks.get(), self))
        return self

    def __exit__(self, *_: object) -> None:
        self._end = time.perf_counter()
        if self._token is not None:
            _open_clocks.reset(self._token)

    def seconds(self) -> float:
        """Time so far (or until the block ended), without the waiting."""
        end = self._end or time.perf_counter()
        return max(end - self._start - self.waited, 0.0)


class Pacer(BaseRateLimiter):
    """Spaces out model calls to stay under a requests-per-minute limit.

    New AWS accounts may call a Bedrock model only 20 times per minute. Every open Stopwatch
    is told how long a call waited, so measured response times stay honest."""

    def __init__(self, per_minute: float) -> None:
        self.interval = 60.0 / per_minute
        self._next = 0.0
        self._lock = threading.Lock()

    def _reserve(self, blocking: bool) -> float | None:
        """Book the next free start time; the delay until then (None: would have to wait)."""
        with self._lock:
            now = time.monotonic()
            start = max(now, self._next)
            if not blocking and start > now:
                return None
            self._next = start + self.interval
        for clock in _open_clocks.get():
            clock.waited += start - now
        return start - now

    def acquire(self, *, blocking: bool = True) -> bool:
        delay = self._reserve(blocking)
        if delay:
            time.sleep(delay)
        return delay is not None

    async def aacquire(self, *, blocking: bool = True) -> bool:
        delay = self._reserve(blocking)
        if delay:
            await asyncio.sleep(delay)
        return delay is not None


def prompt_version(prompt: str, *schemas: type[BaseModel]) -> str:
    """Short hash of what the model is told: the prompt and the JSON schemas of its output or
    tool arguments, whose field descriptions are instructions too."""
    text = prompt + "".join(json.dumps(s.model_json_schema(), sort_keys=True) for s in schemas)
    return hashlib.sha256(text.encode()).hexdigest()[:12]


def structured_method(llm: BaseChatModel) -> str:
    """How the model is made to answer in a JSON schema.

    OpenAI and Claude on Bedrock constrain the output to the schema ("json_schema"). Other
    Bedrock models (Amazon Nova) are made to call one tool whose input is the schema
    ("function_calling")."""
    if isinstance(llm, ChatBedrockConverse) and "anthropic." not in llm.model_id:
        return "function_calling"
    return "json_schema"


def structured(llm: BaseChatModel, schema: type[BaseModel]) -> Runnable:
    """The model answering as `schema`; returns {"raw", "parsed", "parsing_error"} so the
    caller can count tokens and see failures."""
    method = structured_method(llm)
    if isinstance(llm, ChatBedrockConverse):
        return llm.with_structured_output(schema, method=method, include_raw=True)
    return llm.with_structured_output(schema, method=method, strict=True, include_raw=True)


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
