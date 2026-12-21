"""The LongMemEval judge: the benchmark's own prompts, one per question type.

The prompt texts below are copied from LongMemEval (src/evaluation/evaluate_qa.py,
https://github.com/xiaowu0162/LongMemEval) under its MIT licence:

    MIT License

    Copyright (c) 2024 Di Wu

    Permission is hereby granted, free of charge, to any person obtaining a copy
    of this software and associated documentation files (the "Software"), to deal
    in the Software without restriction, including without limitation the rights
    to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
    copies of the Software, and to permit persons to whom the Software is
    furnished to do so, subject to the following conditions:

    The above copyright notice and this permission notice shall be included in all
    copies or substantial portions of the Software.

    THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
    IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
    FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
    AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
    LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
    OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
    SOFTWARE.

As there, the judge answers with temperature 0, and a reply that contains "yes" counts as
correct. A judge that reasons first (gpt-oss) gets more than the 10 tokens of the original,
and only its final text is read, not its reasoning.
"""

from typing import Any

_START = ("I will give you a question, a correct answer, and a response from a model. Please "
          "answer yes if the response contains the correct answer. Otherwise, answer no. ")
_STEPS = ("If the response is equivalent to the correct answer or contains all the intermediate "
          "steps to get the correct answer, you should also answer yes. If the response only "
          "contains a subset of the information required by the answer, answer no. ")
_END = ("\n\nQuestion: {}\n\nCorrect Answer: {}\n\nModel Response: {}\n\n"
        "Is the model response correct? Answer yes or no only.")

TEMPLATES = {
    "plain": _START + _STEPS + _END,
    "temporal-reasoning": (
        _START + _STEPS + "In addition, do not penalize off-by-one errors for the number of "
        "days. If the question asks for the number of days/weeks/months, etc., and the model "
        "makes off-by-one errors (e.g., predicting 19 days when the answer is 18), the model's "
        "response is still correct. " + _END),
    "knowledge-update": (
        _START + "If the response contains some previous information along with an updated "
        "answer, the response should be considered as correct as long as the updated answer is "
        "the required answer." + _END),
    "single-session-preference": (
        "I will give you a question, a rubric for desired personalized response, and a response "
        "from a model. Please answer yes if the response satisfies the desired response. "
        "Otherwise, answer no. The model does not need to reflect all the points in the rubric. "
        "The response is correct as long as it recalls and utilizes the user's personal "
        "information correctly.\n\nQuestion: {}\n\nRubric: {}\n\nModel Response: {}\n\n"
        "Is the model response correct? Answer yes or no only."),
    "abstention": (
        "I will give you an unanswerable question, an explanation, and a response from a model. "
        "Please answer yes if the model correctly identifies the question as unanswerable. The "
        "model could say that the information is incomplete, or some other information is given "
        "but the asked information is not.\n\nQuestion: {}\n\nExplanation: {}\n\n"
        "Model Response: {}\n\nDoes the model correctly identify the question as unanswerable? "
        "Answer yes or no only."),
}
PLAIN_TYPES = ("single-session-user", "single-session-assistant", "multi-session")


def judge_prompt(question_type: str, question: str, answer: str, response: str,
                 abstention: bool) -> str:
    """The benchmark's prompt for this question."""
    if abstention:
        key = "abstention"
    elif question_type in PLAIN_TYPES:
        key = "plain"
    elif question_type in TEMPLATES:
        key = question_type
    else:
        raise ValueError(f"unknown question type {question_type!r}")
    return TEMPLATES[key].format(question, answer, response)


def is_yes(reply: str) -> bool:
    """The benchmark's rule: correct if the reply contains "yes"."""
    return "yes" in reply.lower()


def reply_text(content: Any) -> str:
    """The final text of a reply; reasoning blocks are left out."""
    if isinstance(content, str):
        return content.strip()
    return "".join(b.get("text", "") for b in content
                   if isinstance(b, dict) and b.get("type") == "text").strip()
