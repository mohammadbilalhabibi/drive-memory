"""LongMemEval baseline, fairer version: the instructions are repeated after the chat history.

    python eval/run_longmem_repeat.py --set tune --name final --rpm 3
    python eval/run_longmem_repeat.py --set main --name final --rpm 3

In the frozen baseline (run_longmem_eval.py, --system history) the instructions stand only
before the history. With about 108,000 tokens of chat after them, Nova Lite often answered that
it had no access to the user's information. Here the same instructions, the date and the
question follow the history; model, history and instructions are the same. Added after the
first result was known, so it is reported next to it and does not replace it.
"""

import argparse
import asyncio
import time

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage
from run_longmem_eval import _answer_document, _questions, _save

from drivemem.config import Settings, get_settings
from drivemem.llm import Stopwatch, Usage, check_llm_settings, make_llm
from drivemem.longmem.answer import PROMPT_VERSION, SYSTEM_PROMPT, LmeReply, history_text
from drivemem.longmem.data import LmeQuestion

SYSTEM = "history_repeated"


def render_repeated(q: LmeQuestion) -> str:
    """The whole history, then the instructions again, the date and the question."""
    return (f"{history_text(q.sessions)}\n\n"
            f"That was the whole chat history. Your instructions again:\n\n{SYSTEM_PROMPT}\n\n"
            f"Today is {q.asked_at:%A, %Y-%m-%d %H:%M}.\n\n"
            f"Question from the user:\n<<<\n{q.question}\n>>>")


async def ask(llm: BaseChatModel, q: LmeQuestion) -> LmeReply:
    """One answer; a failed call is kept as an error, as in the frozen baseline."""
    messages = [SystemMessage(SYSTEM_PROMPT), HumanMessage(render_repeated(q))]
    with Stopwatch() as clock:
        try:
            message = await llm.ainvoke(messages)
        except Exception as exc:  # one failed call must not stop an evaluation
            return LmeReply("", Usage(calls=1), clock.seconds(),
                            f"{type(exc).__name__}: {exc}"[:300])
    return LmeReply(str(message.content), Usage.from_message(message), clock.seconds())


async def run(args: argparse.Namespace, settings: Settings) -> None:
    questions = _questions(args)
    llm = make_llm(settings, args.rpm)
    limit = asyncio.Semaphore(args.concurrency)

    async def one(q: LmeQuestion) -> LmeReply:
        async with limit:
            return await ask(llm, q)

    started = time.perf_counter()
    replies = await asyncio.gather(*(one(q) for q in questions))
    rows = [{"qid": q.qid, "answer": r.text, "error": r.error,
             "input_tokens": r.usage.input_tokens, "output_tokens": r.usage.output_tokens,
             "seconds": round(r.latency_s, 2)} for q, r in zip(questions, replies, strict=True)]
    path = _save(f"lme_answers_{args.set}_{args.haystack}_{SYSTEM}_{args.name}",
                 _answer_document(args, settings, SYSTEM, rows, replies,
                                  time.perf_counter() - started,
                                  {"answer_prompt_version": PROMPT_VERSION}))
    print(f"wrote {path.name}: {sum(bool(r.error) for r in replies)} errors, "
          f"${sum((r.usage for r in replies), Usage()).cost_usd(settings):.4f}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--set", choices=["main", "tune"], required=True)
    parser.add_argument("--haystack", choices=["s", "oracle"], default="s")
    parser.add_argument("--name", required=True)
    parser.add_argument("--questions", type=int, default=0, help="only the first N")
    parser.add_argument("--concurrency", type=int, default=2)
    parser.add_argument("--rpm", type=float, default=3, help="model calls per minute")
    args = parser.parse_args()
    settings = get_settings()
    check_llm_settings(settings)
    asyncio.run(run(args, settings))


if __name__ == "__main__":
    main()
