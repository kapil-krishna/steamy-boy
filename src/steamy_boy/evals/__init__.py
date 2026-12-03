"""Golden-question evals (R17): ask each question several times and score every answer
with deterministic checks. LLM answers vary between runs, so we report pass rates.

Checks (in `questions.json`):
- `used_tool:<name>`: the agent called that tool.
- `no_tools`: the agent called no tools.
- `numbers_grounded`: every number in the answer appears in a tool result or the
  question (R6). Rounding a result to fewer decimals (96.1 -> 96) is allowed.
- `mentions:<regex>`: the answer matches the regex (case-insensitive).
- `refuses`: the answer says it can't answer.
"""

import json
import re
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from steamy_boy.agent import AgentAnswer

QUESTIONS_FILE = Path(__file__).with_name("questions.json")

REFUSAL = re.compile(
    r"can(?:'|’)?not|can(?:'|’)t|unable|not able|don(?:'|’)t have|no (?:data|tool|information)"
    r"|not available|outside|beyond",
    re.IGNORECASE,
)
_NUMBER = re.compile(r"\d+(?:\.\d+)?")
_SEP = "[,\u00a0\u202f\u2009 ]"
_THOUSANDS_SEP = re.compile(rf"(?<=\d){_SEP}(?=\d{{3}}(?!\d))")
"""A comma or (narrow, no-break) space between digit groups: "1,127" or "1 127"."""
_WRITTEN_NUMBER = re.compile(rf"\d{{1,3}}(?:{_SEP}\d{{3}})+(?!\d|\.\d)|\d+(?:\.\d+)?")
"""A number as written in an answer, either grouped ("1 127") or plain ("94.1")."""


class Question(BaseModel):
    id: str
    category: str
    question: str
    checks: list[str]


class RunResult(BaseModel):
    question_id: str
    category: str
    passed: bool
    failed_checks: list[str]
    answer: str
    error: str | None = None


def load_questions(path: Path = QUESTIONS_FILE) -> list[Question]:
    return [Question.model_validate(q) for q in json.loads(path.read_text())]


def run_evals(
    questions: list[Question], ask: Callable[[str], AgentAnswer], runs: int
) -> list[RunResult]:
    """Ask every question `runs` times. An exception counts as a failed run."""
    results = []
    for q in questions:
        for _ in range(runs):
            try:
                answer = ask(q.question)
            except Exception as exc:  # any failure is a failed run, not a crashed eval
                results.append(
                    RunResult(
                        question_id=q.id,
                        category=q.category,
                        passed=False,
                        failed_checks=["error"],
                        answer="",
                        error=f"{type(exc).__name__}: {exc}",
                    )
                )
                continue
            failed = [_explain(c, q.question, answer) for c in q.checks]
            failed = [f for f in failed if f is not None]
            results.append(
                RunResult(
                    question_id=q.id,
                    category=q.category,
                    passed=not failed,
                    failed_checks=failed,
                    answer=answer.text,
                )
            )
    return results


def check(name: str, question: str, answer: AgentAnswer) -> bool:
    kind, _, arg = name.partition(":")
    match kind:
        case "used_tool":
            return any(step.tool == arg for step in answer.evidence)
        case "no_tools":
            return not answer.evidence
        case "numbers_grounded":
            return not ungrounded_numbers(question, answer)
        case "mentions":
            return re.search(arg, answer.text, re.IGNORECASE) is not None
        case "refuses":
            return REFUSAL.search(answer.text) is not None
    raise ValueError(f"Unknown check {name!r}")


def _explain(name: str, question: str, answer: AgentAnswer) -> str | None:
    """None if the check passes, else the check name plus whatever helps diagnose it."""
    if check(name, question, answer):
        return None
    if name == "numbers_grounded":
        return f"{name} (not in any tool result: {', '.join(ungrounded_numbers(question, answer))})"
    if name.startswith("used_tool") or name == "no_tools":
        return f"{name} (called: {[step.tool for step in answer.evidence] or 'nothing'})"
    return name


def ungrounded_numbers(question: str, answer: AgentAnswer) -> list[str]:
    """Numbers in the answer that no tool result (or the question) contains."""
    allowed: set[float] = set(_numbers_in_text(question))
    for step in answer.evidence:
        allowed.update(_numbers_in_tool_output(step.arguments))
        allowed.update(_numbers_in_tool_output(step.result))

    def grounded(written: str) -> bool:
        decimals = len(written.partition(".")[2])
        return any(round(a, decimals) == float(written) for a in allowed)

    missing = []
    for written in _WRITTEN_NUMBER.findall(answer.text):
        parts = re.split(_SEP, written)
        # "1 127" is one number but "50 100" may be two, so accept either reading.
        if not (grounded("".join(parts)) or all(grounded(p) for p in parts)):
            missing.append(written)
    return missing


def _numbers_in_text(text: str) -> Iterator[float]:
    return (float(n) for n in _NUMBER.findall(_THOUSANDS_SEP.sub("", text)))


def _numbers_in_tool_output(text: str) -> Iterator[float]:
    try:
        data = json.loads(text)
    except ValueError:
        yield from _numbers_in_text(text)
        return
    yield from _numbers_in_json(data)


def _numbers_in_json(data: Any) -> Iterator[float]:
    if isinstance(data, bool):
        return
    if isinstance(data, int | float):
        yield float(data)
    elif isinstance(data, str):
        yield from _numbers_in_text(data)  # labels like "2-10h"
    elif isinstance(data, dict):
        for value in data.values():
            yield from _numbers_in_json(value)
    elif isinstance(data, list):
        for value in data:
            yield from _numbers_in_json(value)


def report(results: list[RunResult]) -> str:
    """Pass rates per question and per category, plus every failure's details."""
    lines = ["Per question:"]
    for qid, group in _group(results, lambda r: r.question_id):
        lines.append(f"  {_rate(group)}  {qid}")
    lines.append("Per category:")
    for category, group in _group(results, lambda r: r.category):
        lines.append(f"  {_rate(group)}  {category}")
    lines.append(f"Overall: {_rate(results)}")

    failures = [r for r in results if not r.passed]
    if failures:
        lines.append("\nFailures:")
    for r in failures:
        detail = r.error or ", ".join(r.failed_checks)
        snippet = " ".join(r.answer.split())[:300]
        lines.append(f"- {r.question_id}: {detail}\n    {snippet}")
    return "\n".join(lines)


def _group(
    results: list[RunResult], key: Callable[[RunResult], str]
) -> list[tuple[str, list[RunResult]]]:
    groups: dict[str, list[RunResult]] = {}
    for r in results:
        groups.setdefault(key(r), []).append(r)
    return list(groups.items())


def _rate(group: list[RunResult]) -> str:
    passed = sum(r.passed for r in group)
    return f"{passed}/{len(group)} ({passed / len(group):.0%})"
