"""The memory step's gate: a message that states no fact changes no memory."""

from datetime import datetime

from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableLambda

from drivemem.memory.extractor import Changes, LLMExtractor, Operation

ADD = Operation(action="add", about="driver", lasting=True, memory_id=None,
                topic="partner's name", value="Anna", statement="The driver's partner is Anna.")


def extractor_returning(changes: Changes) -> LLMExtractor:
    """An extractor whose model answers with `changes`."""
    extractor = LLMExtractor.__new__(LLMExtractor)
    extractor._chain = RunnableLambda(  # noqa: SLF001
        lambda _: {"raw": AIMessage(""), "parsed": changes, "parsing_error": None})
    return extractor


async def test_operations_of_a_message_that_states_no_fact_are_dropped():
    made_up = Changes(states_fact=False, operations=[ADD])
    result = await extractor_returning(made_up).extract("What do you know about me?",
                                                         datetime(2026, 1, 5), [])
    assert result.operations == [] and result.error is None
    kept = Changes(states_fact=True, operations=[ADD])
    result = await extractor_returning(kept).extract("My partner is Anna.",
                                                     datetime(2026, 1, 5), [])
    assert result.operations == [ADD]


def test_a_model_that_leaves_out_the_gate_is_taken_at_its_operations():
    changes = Changes.model_validate({"operations": [ADD.model_dump()]})
    assert changes.states_fact is True and changes.operations == [ADD]


def test_no_fact_without_the_empty_operations_list_still_parses():
    changes = Changes.model_validate({"states_fact": False})
    assert changes.states_fact is False and changes.operations == []
