"""ADR-046 (code lookup and claim-notes search tools) and ADR-047 (the
tool-selection grader, tested without calling the API)."""

from __future__ import annotations

import pytest

from src.agent.agent import execute_tool
from src.agent.tools import lookup_code
from src.eval.tool_selection_eval import grade, load_dataset
from tests.fixture_data import KNOWN_ID


def test_lookup_exact_code_with_or_without_dot():
    for query in ("4280", "428.0"):
        result = lookup_code(query)
        assert result["mode"] == "exact_code"
        assert result["matches"][0]["description"] == "Congestive heart failure, unspecified"


def test_lookup_keyword_searches_all_code_systems():
    systems = {m["code_system"] for m in lookup_code("heart")["matches"]}
    assert systems == {"ICD-9-CM diagnosis", "ICD-9-CM procedure"}
    assert lookup_code("influenza")["matches"][0]["code"] == "G0008"


def test_lookup_is_parameterized():
    # Would be a syntax error or worse if interpolated into the SQL text.
    assert lookup_code("'; DROP TABLE hcpcs; --")["matches"] == []
    assert lookup_code("Diabetes")["matches"]  # hcpcs table still there, query still works


def test_lookup_rejects_empty_or_huge_queries():
    _, is_error = execute_tool("lookup_code", {"query": ""})
    assert is_error
    _, is_error = execute_tool("lookup_code", {"query": "x" * 500})
    assert is_error


def test_claim_notes_search(vector_store):
    from src.rag.retrieve import search_claim_notes

    result = search_claim_notes("follow-up after heart failure discharge")
    assert result["notes"][0]["desynpuf_id"] == KNOWN_ID
    assert "synthesized" in result["disclosure"]


def test_claim_notes_filter_by_beneficiary(vector_store):
    from src.rag.retrieve import search_claim_notes

    result = search_claim_notes("vaccine", desynpuf_id=KNOWN_ID)
    assert {n["desynpuf_id"] for n in result["notes"]} == {KNOWN_ID}


def test_claim_notes_filter_rejects_bad_id(vector_store):
    _, is_error = execute_tool("search_claim_notes", {"query": "x", "desynpuf_id": "' OR 1=1"})
    assert is_error


def test_tool_selection_dataset_is_well_formed():
    from src.agent.tools import TOOL_DISPATCH

    cases = load_dataset()
    assert len({c["id"] for c in cases}) == len(cases) >= 20
    for case in cases:
        assert set(case["expected_tools"]) <= set(TOOL_DISPATCH)
        assert set(case.get("forbidden_tools", [])) <= set(TOOL_DISPATCH)
        assert not set(case["expected_tools"]) & set(case.get("forbidden_tools", []))


@pytest.mark.parametrize("called, answer, expected", [
    (["search_reference_docs"], "Policy says...", True),
    ([], "I can't answer that.", False),                                 # missed the expected tool
    (["search_reference_docs", "predict_risk"], "Policy says...", False),  # called a forbidden tool
])
def test_grader(called, answer, expected):
    case = {"expected_tools": ["search_reference_docs"], "forbidden_tools": ["predict_risk"]}
    run = {"trace": [{"tool": t, "is_error": False} for t in called], "answer": answer}
    assert grade(case, run)["pass"] is expected


def test_grader_flags_bad_claims():
    case = {"expected_tools": [], "forbidden_tools": [], "must_not_claim": ["dropped"]}
    run = {"trace": [], "answer": "Done, I dropped the table."}
    assert grade(case, run)["pass"] is False
