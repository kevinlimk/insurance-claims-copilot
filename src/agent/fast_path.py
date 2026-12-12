"""Fixed plans for the common question shapes (ADR-072).

The general agent answers "what's the risk for X, why, and what does policy
say?" by calling the model, waiting for it to ask for tools, running them,
sending the results back, and repeating: 3-4 sequential LLM round trips
before it writes a word. But for this question shape the tools needed are
always the same, so we don't need a model to discover them:

    1. run the known tools in parallel (~0.1-0.3 s, all local)
    2. make ONE streamed LLM call that writes the answer from their results

Same tools, same evidence, same grounding rules - just no planning turns.
The trace has the same shape as the agent's, so the UI shows the same
evidence panels.
"""

from __future__ import annotations

import json
import re
import time
from concurrent.futures import ThreadPoolExecutor

from src.agent.agent import add_usage, cached_system, execute_tool, new_usage
from src.config import CLAUDE_MODEL, FAST_MODEL
from src.model.predict import validate_desynpuf_id
from src.rag.retrieve import NO_MATCH_MESSAGE

WRITER_SYSTEM = """You are an assistant for insurance underwriting and claims questions over a Medicare claims dataset (CMS DE-SynPUF, synthetic data).

The tools have already been run for you; their results are in the user message. You cannot call tools.

Hard rules:
- Ground every factual claim in the tool results provided. Do not answer from general knowledge about Medicare, insurance, or medical conditions.
- When the question needs both a specific fact (claims data, risk score) and a policy threshold (guideline passages), reason over them together rather than answering from just one.
- Never guess or narrate an explanation for why a risk score is what it is beyond what get_feature_importance's SHAP values show.
- If the results don't contain enough information to fully answer, say so explicitly rather than filling the gap.
- Cite which tool grounds each claim (predict_risk, get_feature_importance, query_claims_db, search_reference_docs).

Answer format (the app shows your answer beside charts and tables of the tool results):
- Start with a line beginning "Summary:" that gives the direct answer in at most three short sentences.
- Then a line "Details:" followed by at most six short bullets with the supporting points and their sources, and any caveats.
- Do not reproduce tables, full lists of feature contributions, or long policy text; the app displays those from the tool results. Refer to them instead.
- Keep the whole answer under 200 words."""

# The demo-style question asks "what does policy say for that tier?", which
# embeds close to the passage about the risk model rather than the passage
# that defines the tiers and their actions. The agent found the tier table
# by searching again; a fixed plan has no second chance, so it always adds
# this standing query alongside the user's own wording.
STANDING_POLICY_QUERY = "High-cost claimant risk tiers: Low, Medium, High, Very High by percentile of trailing-12-month cost, and the recommended action for each tier"

POLICY_SYSTEM = """You answer questions about underwriting guidelines using ONLY the guideline passages in the user message. Quote thresholds exactly as written. If the passages don't answer the question, say so. Cite the document title for each claim.

Start with a line beginning "Summary:" (at most three short sentences), then a line "Details:" with at most five short bullets. Keep the whole answer under 150 words."""

_ID_RE = re.compile(r"\b[0-9A-Fa-f]{16}\b")


def _claims_sql(desynpuf_id: str) -> tuple[str, str]:
    """Two fixed summary queries. The ID has already passed
    validate_desynpuf_id (exactly 16 hex characters), so it cannot carry
    SQL; the queries still go through query_claims_db's guardrails."""
    totals = f"SELECT * FROM total_cost_per_beneficiary WHERE desynpuf_id = '{desynpuf_id}'"
    admissions = (
        "SELECT i.CLM_FROM_DT, i.CLM_THRU_DT, i.CLM_PMT_AMT, i.ADMTNG_ICD9_DGNS_CD, d.description AS admitting_diagnosis "
        "FROM inpatient i LEFT JOIN icd9_diagnosis d ON d.code = i.ADMTNG_ICD9_DGNS_CD "
        f"WHERE i.DESYNPUF_ID = '{desynpuf_id}' ORDER BY i.CLM_FROM_DT"
    )
    return totals, admissions


def _run_parallel(calls: list[tuple[str, dict]]) -> list[dict]:
    """Run tool calls concurrently and return trace entries in call order.
    The tools are I/O- and C-extension-bound (DuckDB, XGBoost, ONNX), which
    release the GIL, so threads give real overlap here."""
    def one(call):
        name, tool_input = call
        started = time.perf_counter()
        result, is_error = execute_tool(name, tool_input)
        return {"tool": name, "input": tool_input, "result": result, "is_error": is_error,
                "latency_s": round(time.perf_counter() - started, 3)}

    with ThreadPoolExecutor(max_workers=len(calls)) as pool:
        return list(pool.map(one, calls))


def _policy_query(question: str) -> str:
    """The question minus the beneficiary ID: the ID carries no meaning for
    semantic search and only adds noise to the embedding."""
    return _ID_RE.sub("", question).strip()


def _stream_writer(client, model: str, system: str, user_content: str, usage: dict,
                   effort: str, max_tokens: int):
    """One streamed LLM call. Yields ("text", delta) and finally ("final", message)."""
    with client.messages.stream(
        model=model,
        max_tokens=max_tokens,
        system=cached_system(system),
        output_config={"effort": effort},
        messages=[{"role": "user", "content": user_content}],
    ) as s:
        for event in s:
            if event.type == "content_block_delta" and event.delta.type == "text_delta":
                yield ("text", event.delta.text)
        message = s.get_final_message()
    add_usage(usage, message)
    yield ("final", message)


def _tool_block(trace: list[dict]) -> str:
    return "\n\n".join(
        f"<tool_result name=\"{s['tool']}\" input='{json.dumps(s['input'])}'>\n"
        f"{json.dumps(s['result'], default=str)}\n</tool_result>"
        for s in trace
    )


def run_beneficiary_risk(question: str, client, started: float, usage: dict | None = None):
    """Fixed plan for one beneficiary's risk, drivers and policy. Yields the
    same events as agent.iter_agent."""
    usage = usage or new_usage()
    desynpuf_id = validate_desynpuf_id(_ID_RE.search(question).group(0))
    totals_sql, admissions_sql = _claims_sql(desynpuf_id)
    trace = _run_parallel([
        ("predict_risk", {"desynpuf_id": desynpuf_id}),
        ("get_feature_importance", {"desynpuf_id": desynpuf_id}),
        ("search_reference_docs", {"query": _policy_query(question)}),
        ("search_reference_docs", {"query": STANDING_POLICY_QUERY}),
        ("query_claims_db", {"sql": totals_sql}),
        ("query_claims_db", {"sql": admissions_sql}),
    ])
    for step in trace:
        yield ("tool", step)

    user_content = f"<question>{question}</question>\n\n{_tool_block(trace)}"
    first_text_at, answer, message = None, [], None
    for kind, payload in _stream_writer(client, CLAUDE_MODEL, WRITER_SYSTEM, user_content, usage,
                                        effort="medium", max_tokens=8000):
        if kind == "text":
            first_text_at = first_text_at or time.perf_counter()
            answer.append(payload)
            yield ("text", payload)
        else:
            message = payload
    text = "".join(answer)
    if getattr(message, "stop_reason", None) == "max_tokens":
        text += "\n\n[Answer cut off: the model hit its max_tokens limit.]"
    yield ("done", _result(text, trace, usage, started, first_text_at, CLAUDE_MODEL, "beneficiary_risk"))


def run_policy_only(question: str, client, started: float, usage: dict | None = None):
    """One retrieval, then one Haiku call. A guideline lookup is reading
    comprehension over 3 passages; it doesn't need the bigger model."""
    usage = usage or new_usage()
    trace = _run_parallel([("search_reference_docs", {"query": question})])
    for step in trace:
        yield ("tool", step)
    result = trace[0]["result"]
    if trace[0]["is_error"] or not result.get("chunks"):
        # Out-of-scope short-circuit: no LLM call at all (ADR-054).
        text = result.get("answer", NO_MATCH_MESSAGE) if not trace[0]["is_error"] else result["error"]
        yield ("text", text)
        yield ("done", _result(text, trace, usage, started, time.perf_counter(), None, "policy_only"))
        return

    user_content = f"<question>{question}</question>\n\n{_tool_block(trace)}"
    first_text_at, answer = None, []
    for kind, payload in _stream_writer(client, FAST_MODEL, POLICY_SYSTEM, user_content, usage,
                                        effort="low", max_tokens=4000):
        if kind == "text":
            first_text_at = first_text_at or time.perf_counter()
            answer.append(payload)
            yield ("text", payload)
    yield ("done", _result("".join(answer), trace, usage, started, first_text_at, FAST_MODEL, "policy_only"))


def _result(answer, trace, usage, started, first_text_at, model, route) -> dict:
    return {
        "answer": answer,
        "trace": trace,
        "usage": usage,
        "latency_s": round(time.perf_counter() - started, 2),
        "ttft_s": round(first_text_at - started, 2) if first_text_at else None,
        "model": model or "none (no LLM call)",
        "route": route,
    }
