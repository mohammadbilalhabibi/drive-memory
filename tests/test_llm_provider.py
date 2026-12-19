"""Choosing the model provider (no network calls)."""

from langchain_aws import ChatBedrockConverse
from langchain_openai import ChatOpenAI

from drivemem.config import Settings
from drivemem.llm import make_llm, structured_method


def test_openai_is_the_default():
    llm = make_llm(Settings(_env_file=None, llm_api_key="x"))
    assert isinstance(llm, ChatOpenAI) and structured_method(llm) == "json_schema"


def test_bedrock_uses_the_region_and_model_and_no_key():
    settings = Settings(_env_file=None, llm_provider="bedrock", aws_region="eu-central-1",
                        llm_model="eu.amazon.nova-lite-v1:0")
    llm = make_llm(settings)
    assert isinstance(llm, ChatBedrockConverse)
    assert llm.model_id == "eu.amazon.nova-lite-v1:0" and llm.region_name == "eu-central-1"
    assert structured_method(llm) == "function_calling"  # Nova: one forced tool call


def test_claude_on_bedrock_uses_the_json_schema():
    llm = make_llm(Settings(_env_file=None, llm_provider="bedrock",
                            llm_model="eu.anthropic.claude-haiku-4-5-20251001-v1:0"))
    assert structured_method(llm) == "json_schema"


async def test_pacer_spaces_out_model_calls_and_the_stopwatch_leaves_out_the_wait():
    import time
    from itertools import repeat

    from langchain_core.language_models import GenericFakeChatModel
    from langchain_core.messages import AIMessage

    from drivemem.llm import Pacer, Stopwatch

    model = GenericFakeChatModel(messages=repeat(AIMessage("ok")), rate_limiter=Pacer(600))
    start = time.monotonic()
    with Stopwatch() as clock:
        for _ in range(4):  # one call every 0.1 s
            await model.ainvoke("hi")
    # Windows clocks tick every ~15 ms, so allow a little slack.
    assert time.monotonic() - start >= 0.25
    assert clock.waited >= 0.25
    assert clock.seconds() < 0.1


def test_make_llm_paces_only_when_asked():
    from drivemem.config import Settings
    from drivemem.llm import Pacer, make_llm

    assert make_llm(Settings(_env_file=None, llm_api_key="x")).rate_limiter is None
    paced = make_llm(Settings(_env_file=None, llm_api_key="x"), calls_per_minute=18)
    assert isinstance(paced.rate_limiter, Pacer)
    assert abs(paced.rate_limiter.interval - 60 / 18) < 1e-9


def test_final_text_is_plain_text_without_reasoning_or_tags():
    from langchain_core.messages import AIMessage

    from drivemem.agents.loop import LoopResult

    nova = AIMessage(content=[
        {"type": "reasoning_content", "reasoning_content": {"text": "hidden"}},
        {"type": "text", "text": "\n<thinking>plan</thinking><response> Car is set. </response>"}])
    assert LoopResult(messages=[nova]).final_text == "Car is set."
    assert LoopResult(messages=[AIMessage("Hello.")]).final_text == "Hello."


def test_prompt_version_changes_with_a_field_description() -> None:
    from pydantic import BaseModel, Field

    from drivemem.llm import prompt_version

    class Before(BaseModel):
        known: bool = Field(description="True if known.")

    class After(BaseModel):
        known: bool = Field(description="True only if the information answers it.")

    assert prompt_version("Answer.", Before) != prompt_version("Answer.", After)
    assert prompt_version("Answer.", Before) == prompt_version("Answer.", Before)
