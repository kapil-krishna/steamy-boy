import json
from typing import cast

import psycopg
import pytest
from llm_fakes import ScriptedModel, answer, tool_call

from steamy_boy.agent import AgentStepLimitError, ask
from steamy_boy.llm.types import ToolSpec
from steamy_boy.tools import Tool

APP_ID = 2742830
NO_DB = cast(psycopg.Connection, object())

ECHO_SPEC = ToolSpec(name="echo", description="Echoes its input.", parameters={})


def echo_tool(calls: list[tuple[int, str]]) -> Tool:
    """A fake tool that records what it was given and returns a fixed result."""

    def run(conn: psycopg.Connection, app_id: int, arguments: str) -> str:
        calls.append((app_id, arguments))
        return '{"count": 42}'

    return Tool(ECHO_SPEC, run)


def test_answers_directly_when_no_tool_is_needed():
    model = ScriptedModel(answer("Hello."))

    result = ask(NO_DB, model, APP_ID, "Hi?", tools=[])

    assert result.text == "Hello."
    assert result.evidence == []


def test_runs_the_requested_tool_and_sends_the_result_back():
    calls: list[tuple[int, str]] = []
    model = ScriptedModel(tool_call("echo", '{"x": 1}', call_id="c1"), answer("There are 42."))

    result = ask(NO_DB, model, APP_ID, "How many?", tools=[echo_tool(calls)])

    assert result.text == "There are 42."
    assert calls == [(APP_ID, '{"x": 1}')]  # app_id from the caller, not the model
    second_messages, tools_offered = model.calls[1]
    assert second_messages[-1].role == "tool"
    assert second_messages[-1].tool_call_id == "c1"
    assert second_messages[-1].content == '{"count": 42}'
    assert [t.name for t in tools_offered] == ["echo"]
    assert [(e.tool, e.result) for e in result.evidence] == [("echo", '{"count": 42}')]


def test_unknown_tool_gets_an_error_the_model_can_recover_from():
    model = ScriptedModel(tool_call("made_up"), answer("Sorry, I can't answer that."))

    result = ask(NO_DB, model, APP_ID, "?", tools=[echo_tool([])])

    error = json.loads(model.calls[1][0][-1].content or "")
    assert "made_up" in error["error"]
    assert "echo" in error["error"]
    assert result.text == "Sorry, I can't answer that."


def test_stops_after_the_round_limit():
    model = ScriptedModel(*[tool_call("echo") for _ in range(3)])

    with pytest.raises(AgentStepLimitError):
        ask(NO_DB, model, APP_ID, "?", tools=[echo_tool([])], max_rounds=3)


def test_totals_usage_across_rounds():
    model = ScriptedModel(tool_call("echo"), answer("Done."))

    result = ask(NO_DB, model, APP_ID, "?", tools=[echo_tool([])])

    assert (result.input_tokens, result.output_tokens) == (20, 10)
    assert result.models == ["fake-model", "fake-model"]


def test_system_prompt_comes_first_and_question_second():
    model = ScriptedModel(answer("ok"))

    ask(NO_DB, model, APP_ID, "Is it good?", tools=[])

    first, second = model.calls[0][0][:2]
    assert first.role == "system"
    assert (second.role, second.content) == ("user", "Is it good?")
