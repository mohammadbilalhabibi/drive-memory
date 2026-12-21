"""Judge LongMemEval answers with the benchmark's own prompts, or show tuning answers.

    python eval/judge_longmem.py judge --answers lme_answers_main_s_memory_v1
    python eval/judge_longmem.py judge --answers ... --judge-provider openai \
        --judge-model gpt-4o-2024-08-06 --price-input 2.5 --price-output 10
    python eval/judge_longmem.py show --answers lme_answers_tune_oracle_memory_v1

This is the only script that reads data/longmemeval/truth. `show` prints answers next to the
correct ones, and only for the tuning set: the main set is seen only through the judge.

The default judge is OpenAI's open-weight gpt-oss-120b on Amazon Bedrock (Frankfurt list
price $0.20 / $0.79 per million input / output tokens), with low reasoning effort. The
benchmark's authors use gpt-4o; Nova never judges Nova.
"""

import argparse
import asyncio
import json
from collections import defaultdict
from datetime import UTC, datetime
from typing import Any

from langchain_aws import ChatBedrockConverse
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage

from drivemem.config import PROJECT_ROOT, get_settings
from drivemem.llm import Pacer, Usage, make_llm
from drivemem.longmem.data import read_truth
from drivemem.longmem.judge import is_yes, judge_prompt, reply_text
from drivemem.scoring import rate

TRUTH = PROJECT_ROOT / "data" / "longmemeval" / "truth"
RESULTS = PROJECT_ROOT / "eval" / "results"


def _answers(name: str) -> dict[str, Any]:
    return json.loads((RESULTS / f"{name}.json").read_text("utf-8"))


def judge_llm(args: argparse.Namespace) -> BaseChatModel:
    """The judge model: temperature 0; a reasoning model gets room to reason, briefly."""
    if "nova" in args.judge_model:
        raise SystemExit("Nova does not judge Nova")
    settings = get_settings()
    if args.judge_provider == "openai":
        return make_llm(settings.model_copy(update={
            "llm_provider": "openai", "llm_model": args.judge_model, "llm_temperature": 0.0,
            "llm_max_output_tokens": 10}), args.rpm)
    return ChatBedrockConverse(
        model=args.judge_model, region_name=settings.aws_region,
        credentials_profile_name=settings.llm_aws_profile or None, temperature=0.0,
        max_tokens=args.max_tokens, rate_limiter=Pacer(args.rpm) if args.rpm else None,
        additional_model_request_fields={"reasoning_effort": "low"}
        if "gpt-oss" in args.judge_model else None)


async def judge(args: argparse.Namespace) -> None:
    document = _answers(args.answers)
    truth = read_truth(TRUTH / f"{document['run']['set']}.jsonl")
    llm = judge_llm(args)
    limit = asyncio.Semaphore(args.concurrency)

    async def one(row: dict[str, Any]) -> tuple[bool, str, Usage]:
        t = truth[row["qid"]]
        prompt = judge_prompt(t.question_type, t.question, t.answer, row["answer"], t.abstention)
        async with limit:
            message = await llm.ainvoke([HumanMessage(prompt)])
        reply = reply_text(message.content)
        return is_yes(reply), reply, Usage.from_message(message)

    verdicts = await asyncio.gather(*(one(r) for r in document["rows"]))
    by_type: dict[str, list[bool]] = defaultdict(list)
    rows = []
    for row, (ok, reply, _) in zip(document["rows"], verdicts, strict=True):
        t = truth[row["qid"]]
        by_type[t.question_type].append(ok)
        if t.abstention:
            by_type["abstention (all types)"].append(ok)
        rows.append({"qid": row["qid"], "question_type": t.question_type,
                     "abstention": t.abstention, "correct": ok, "judge_reply": reply})
    usage = sum((u for _, _, u in verdicts), Usage())
    all_ok = [ok for ok, _, _ in verdicts]
    result = {
        "run": {"answers": args.answers, **{k: document["run"][k] for k in (
            "set", "haystack", "system", "model")}, "judge_provider": args.judge_provider,
            "judge_model": args.judge_model,
            "date": datetime.now(UTC).isoformat(timespec="seconds")},
        "accuracy": rate(sum(all_ok), len(all_ok)),
        "by_type": {k: rate(sum(v), len(v)) for k, v in sorted(by_type.items())},
        "judge_llm": {"calls": usage.calls, "input_tokens": usage.input_tokens,
                      "output_tokens": usage.output_tokens,
                      "cost_usd": round((usage.input_tokens * args.price_input
                                         + usage.output_tokens * args.price_output) / 1e6, 5)},
        "answering": {k: document[k] for k in ("llm", "input_tokens_per_question", "errors")},
        "rows": rows,
    }
    if "write_llm" in document:
        result["writing"] = document["write_llm"]
    tag = args.judge_model.split("/")[-1].replace(":", "-")
    path = RESULTS / f"lme_judged_{args.answers.removeprefix('lme_answers_')}_{tag}.json"
    path.write_text(json.dumps(result, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"accuracy {result['accuracy']}")
    for k, v in result["by_type"].items():
        print(f"  {k:32} {v['k']}/{v['n']}")
    print(f"judge cost ${result['judge_llm']['cost_usd']}; wrote {path.name}")


def show(args: argparse.Namespace) -> None:
    document = _answers(args.answers)
    if document["run"]["set"] != "tune":
        raise SystemExit("only tuning answers are shown")
    truth = read_truth(TRUTH / "tune.jsonl")
    for row in document["rows"]:
        t = truth[row["qid"]]
        print(f"== {row['qid']} [{t.question_type}{', abstention' if t.abstention else ''}]")
        print(f"Q: {t.question}\nTRUE: {t.answer}\nGOT: {row['answer'] or row['error']}\n")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=["judge", "show"])
    parser.add_argument("--answers", required=True, help="answer file name without .json")
    parser.add_argument("--judge-provider", choices=["openai", "bedrock"], default="bedrock")
    parser.add_argument("--judge-model", default="openai.gpt-oss-120b-1:0")
    parser.add_argument("--max-tokens", type=int, default=1000, help="Bedrock judges only")
    parser.add_argument("--price-input", type=float, default=0.20, help="USD per 1M input tokens")
    parser.add_argument("--price-output", type=float, default=0.79,
                        help="USD per 1M output tokens")
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--rpm", type=float, default=0)
    args = parser.parse_args()
    if args.command == "show":
        show(args)
    else:
        asyncio.run(judge(args))


if __name__ == "__main__":
    main()
