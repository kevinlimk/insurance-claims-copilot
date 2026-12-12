"""ADR-070 to ADR-075: precomputed scores, streaming, fixed plans, prompt
caching, routing and the answer cache. Fake Anthropic clients only - no API
key or network needed."""

from __future__ import annotations

import json
from types import SimpleNamespace

import anthropic
import pytest

from src.agent import agent, answer_cache, copilot, fast_path, router
from src.model import precompute, predict
from tests.fixture_data import KNOWN_ID


# --- precomputed risk scores (ADR-070) ---------------------------------------

@pytest.fixture(scope="module")
def risk_cache():
    precompute.build_risk_cache()
    yield
    precompute.reset()


def _strip(d):
    return {k: v for k, v in d.items() if k != "served_from"}


def test_precomputed_matches_live(risk_cache):
    cached = predict.predict_risk(KNOWN_ID)
    live = predict.predict_risk(KNOWN_ID, use_cache=False)
    assert cached["served_from"] == "precomputed" and live["served_from"] == "live"
    assert _strip(cached) == _strip(live)

    cached = predict.get_feature_importance(KNOWN_ID, top_n=8)
    live = predict.get_feature_importance(KNOWN_ID, top_n=8, use_cache=False)
    assert _strip(cached) == _strip(live)


def test_stale_cache_is_ignored(risk_cache, monkeypatch):
    precompute.reset()
    monkeypatch.setattr(precompute, "model_fingerprint", lambda: "retrained-model")
    assert precompute.lookup(KNOWN_ID) is None
    assert predict.predict_risk(KNOWN_ID)["served_from"] == "live"
    precompute.reset()


def test_bad_ids_still_rejected_with_cache(risk_cache):
    with pytest.raises(predict.InvalidBeneficiaryIdError):
        predict.predict_risk("' OR 1=1 --")


# --- routing (ADR-075) --------------------------------------------------------

@pytest.mark.parametrize("question,route", [
    ("What's the risk score for beneficiary 35F495900193DFA9, what's driving it, and what "
     "does underwriting policy say we should do about that tier?", "beneficiary_risk"),
    ("Why is 35F495900193DFA9 high risk?", "beneficiary_risk"),
    ("What do the guidelines say about case management referral?", "policy_only"),
    ("Compare 35F495900193DFA9 and 00013D2EFD8E45D1", "agent"),
    ("How many beneficiaries had CHF in 2009?", None),             # rules unsure -> Haiku
    ("What's the risk for 35F495900193DFA9 and how many claims notes mention it?", None),
])
def test_rule_router(question, route):
    assert router.rule_route(question) == route


def _fake_router_client(route_json):
    response = SimpleNamespace(content=[SimpleNamespace(type="text", text=route_json)],
                               usage=SimpleNamespace(input_tokens=300, output_tokens=10), stop_reason="end_turn")
    return SimpleNamespace(messages=SimpleNamespace(create=lambda **kw: response))


def test_llm_router_falls_back_to_agent_on_garbage():
    assert router.llm_route("anything", client=_fake_router_client("not json"))[0] == "agent"
    assert router.llm_route("anything", client=_fake_router_client('{"route": "drop_tables"}'))[0] == "agent"


def test_llm_router_needs_exactly_one_id_for_fixed_plan():
    client = _fake_router_client('{"route": "beneficiary_risk"}')
    assert router.llm_route("risk for nobody in particular", client=client)[0] == "agent"


# --- streaming + fixed plan (ADR-071, ADR-072) --------------------------------

class _FakeStream:
    def __init__(self, text, stop_reason="end_turn", extra_blocks=()):
        self.text = text
        self.message = SimpleNamespace(
            content=[*extra_blocks, SimpleNamespace(type="text", text=text)] if text else list(extra_blocks),
            stop_reason=stop_reason,
            usage=SimpleNamespace(input_tokens=100, output_tokens=20,
                                  cache_read_input_tokens=50, cache_creation_input_tokens=0),
        )

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def __iter__(self):
        for word in self.text.split(" "):
            yield SimpleNamespace(type="content_block_delta",
                                  delta=SimpleNamespace(type="text_delta", text=word + " "))

    def get_final_message(self):
        return self.message


class _FakeMessages:
    def __init__(self, streams):
        self.streams = list(streams)
        self.requests = []

    def stream(self, **kwargs):
        self.requests.append(kwargs)
        return self.streams.pop(0)


def test_fixed_plan_runs_tools_then_one_streamed_call(risk_cache, vector_store):
    fake = _FakeMessages([_FakeStream("The risk is moderate (predict_risk).")])
    client = SimpleNamespace(messages=fake)
    question = f"What's the risk score for {KNOWN_ID} and what's driving it?"
    events = list(fast_path.run_beneficiary_risk(question, client, started=0.0))

    tools = [p["tool"] for k, p in events if k == "tool"]
    assert tools == ["predict_risk", "get_feature_importance", "search_reference_docs",
                     "search_reference_docs", "query_claims_db", "query_claims_db"]
    assert all(not p["is_error"] for k, p in events if k == "tool")
    assert "".join(p for k, p in events if k == "text").strip() == "The risk is moderate (predict_risk)."
    result = events[-1][1]
    assert result["usage"]["llm_calls"] == 1 and result["route"] == "beneficiary_risk"
    # tool results went into the single prompt, and the system prompt carries a cache breakpoint
    request = fake.requests[0]
    assert KNOWN_ID in request["messages"][0]["content"]
    assert request["system"][0]["cache_control"] == {"type": "ephemeral"}


def test_agent_stream_discards_preamble_before_tool_call(monkeypatch):
    tool_block = SimpleNamespace(type="tool_use", name="query_claims_db", id="t1",
                                 input={"sql": "SELECT COUNT(DISTINCT DESYNPUF_ID) FROM beneficiary"})
    fake = _FakeMessages([
        _FakeStream("Let me check.", stop_reason="tool_use", extra_blocks=[tool_block]),
        _FakeStream("There are N beneficiaries (query_claims_db)."),
    ])
    monkeypatch.setattr(anthropic, "Anthropic", lambda **_: SimpleNamespace(messages=fake))
    events = list(agent.iter_agent("How many beneficiaries?"))
    kinds = [k for k, _ in events]
    assert kinds.index("discard_text") < kinds.index("tool")
    result = events[-1][1]
    assert result["answer"] == "There are N beneficiaries (query_claims_db)."
    assert result["usage"]["cache_read_input_tokens"] == 100
    # both breakpoints: system prompt, and automatic on the last message
    assert fake.requests[0]["cache_control"] == {"type": "ephemeral"}
    assert fake.requests[0]["system"][0]["cache_control"] == {"type": "ephemeral"}


# --- answer cache (ADR-074) ---------------------------------------------------

def test_answer_cache_roundtrip_and_normalization():
    answer_cache.clear()
    result = {"answer": "ok", "trace": [], "usage": agent.new_usage(), "latency_s": 5.0, "route": "agent"}
    answer_cache.put("What is X?", result)
    assert answer_cache.get("  what is x  ") == json.loads(json.dumps(result))
    assert answer_cache.get("What is Y?") is None


def test_answer_cache_skips_failures():
    answer_cache.clear()
    answer_cache.put("q", {"answer": "partial\n\n[Answer cut off: the model hit its max_tokens limit.]"})
    answer_cache.put("q2", {"answer": ""})
    assert answer_cache.get("q") is None and answer_cache.get("q2") is None


def test_answer_cache_key_changes_with_model(monkeypatch):
    before = answer_cache.cache_key("same question")
    monkeypatch.setattr(answer_cache, "CLAUDE_MODEL", "some-other-model")
    assert answer_cache.cache_key("same question") != before


def test_copilot_serves_repeat_question_from_cache(monkeypatch):
    answer_cache.clear()
    stored = {"answer": "cached answer", "trace": [], "usage": agent.new_usage(),
              "latency_s": 6.0, "route": "policy_only"}
    answer_cache.put("What do the guidelines say?", stored)
    monkeypatch.setattr(copilot, "make_client", lambda *_: pytest.fail("no API call on a cache hit"))
    result = copilot.answer("what do the guidelines say")
    assert result["cache_hit"] and result["answer"] == "cached answer"
    assert result["original_latency_s"] == 6.0 and result["latency_s"] < 1
