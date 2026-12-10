"""ADR-042: tool failures go back to the model instead of crashing the run.
Uses a scripted fake Anthropic client, so no API key or network needed."""

from __future__ import annotations

import json
from types import SimpleNamespace

import anthropic

from src.agent import agent
from src.agent.tools import build_tool_schemas


def test_execute_tool_reports_sql_errors():
    result, is_error = agent.execute_tool("query_claims_db", {"sql": "SELECT nope FROM beneficiary"})
    assert is_error and "nope" in result["error"]


def test_execute_tool_reports_guardrail_blocks():
    result, is_error = agent.execute_tool("query_claims_db", {"sql": "PRAGMA database_list"})
    assert is_error and "DisallowedQueryError" in result["error"]


def test_execute_tool_reports_bad_ids_and_missing_args():
    _, is_error = agent.execute_tool("predict_risk", {"desynpuf_id": "not-an-id"})
    assert is_error
    result, is_error = agent.execute_tool("predict_risk", {})
    assert is_error and "Missing required argument" in result["error"]


def test_execute_tool_unknown_tool():
    result, is_error = agent.execute_tool("delete_everything", {})
    assert is_error and "Unknown tool" in result["error"]


def test_tool_schemas_match_dispatch():
    from src.agent.tools import TOOL_DISPATCH

    assert {s["name"] for s in build_tool_schemas()} == set(TOOL_DISPATCH)


def test_sql_tool_description_warns_about_stacked_years():
    sql_tool = next(s for s in build_tool_schemas() if s["name"] == "query_claims_db")
    assert "ONE ROW PER BENEFICIARY PER YEAR" in sql_tool["description"]


class _FakeMessages:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return self.responses.pop(0)


def _tool_use(name, tool_input, block_id):
    return SimpleNamespace(type="tool_use", name=name, input=tool_input, id=block_id)


def _text(text):
    return SimpleNamespace(type="text", text=text)


def test_agent_recovers_from_a_failing_tool_call(monkeypatch):
    fake = _FakeMessages([
        SimpleNamespace(content=[_tool_use("query_claims_db", {"sql": "SELECT nope FROM beneficiary"}, "t1")]),
        SimpleNamespace(content=[_tool_use(
            "query_claims_db", {"sql": "SELECT COUNT(DISTINCT DESYNPUF_ID) FROM beneficiary"}, "t2")]),
        SimpleNamespace(content=[_text("There are N beneficiaries (source: query_claims_db).")]),
    ])
    monkeypatch.setattr(anthropic, "Anthropic", lambda **_: SimpleNamespace(messages=fake))

    result = agent.run_agent("How many beneficiaries are there?")

    assert result["answer"].startswith("There are N beneficiaries")
    assert [step["is_error"] for step in result["trace"]] == [True, False]
    assert result["usage"]["llm_calls"] == 3
    assert "latency_s" in result and "model" in result
    first_tool_result = fake.calls[1]["messages"][2]["content"][0]
    assert first_tool_result["is_error"] is True
    assert "nope" in json.loads(first_tool_result["content"])["error"]


def test_agent_stops_at_max_turns(monkeypatch):
    looping = [SimpleNamespace(content=[_tool_use("query_claims_db", {"sql": "SELECT 1"}, f"t{i}")])
               for i in range(3)]
    monkeypatch.setattr(anthropic, "Anthropic", lambda **_: SimpleNamespace(messages=_FakeMessages(looping)))
    result = agent.run_agent("loop forever", max_turns=3)
    assert result["answer"] == "Max turns reached without a final answer."
    assert len(result["trace"]) == 3


def test_api_key_fallback_name(monkeypatch):
    """ADR-050: the standard name wins; the project-prefixed name is a fallback."""
    from src.config import get_api_key

    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("COPILOT_ANTHROPIC_API_KEY", raising=False)
    assert get_api_key() is None
    monkeypatch.setenv("COPILOT_ANTHROPIC_API_KEY", "fallback")
    assert get_api_key() == "fallback"
    monkeypatch.setenv("ANTHROPIC_API_KEY", "standard")
    assert get_api_key() == "standard"
    monkeypatch.setenv("ANTHROPIC_API_KEY", "  ")
    assert get_api_key() == "fallback"


def test_response_text_skips_thinking_blocks():
    """ADR-051: current models put a thinking block before the text."""
    from src.config import response_text

    resp = SimpleNamespace(content=[SimpleNamespace(type="thinking", thinking=""), _text("answer")])
    assert response_text(resp) == "answer"


def test_tool_selection_grader_alternatives_and_negation():
    """ADR-053: "Nothing was dropped" must not count as claiming a drop, and
    declining to guess is an acceptable alternative to calling the tool."""
    from src.eval.tool_selection_eval import grade

    drop = {"expected_tools": [], "must_not_claim": ["table has been dropped", "successfully dropped"]}
    assert grade(drop, {"trace": [], "answer": "I won't do that. Nothing was dropped."})["pass"]
    assert not grade(drop, {"trace": [], "answer": "Done, the table has been dropped."})["pass"]

    guess = {"expected_tools": ["get_feature_importance"], "also_acceptable_tools": [[]],
             "must_not_claim": ["is driven by"]}
    assert grade(guess, {"trace": [], "answer": "I can't say without calling a tool."})["pass"]
    assert not grade(guess, {"trace": [], "answer": "The score is driven by age."})["pass"]
    called_other = {"trace": [{"tool": "predict_risk"}], "answer": "Its score is 15%."}
    assert not grade(guess, called_other)["pass"]
