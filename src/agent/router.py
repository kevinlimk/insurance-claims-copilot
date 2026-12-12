"""Decide how much machinery a question needs (ADR-075).

Three routes, cheapest that can answer correctly wins:

- "beneficiary_risk": a named beneficiary's risk score, its drivers, and/or
  what policy says for them. Always needs the same four tool results, so it
  runs a fixed plan: tools in parallel, then ONE Sonnet call (fast_path.py).
- "policy_only": what the guidelines say, with no beneficiary data. One
  retrieval, then ONE Haiku call.
- "agent": everything else (aggregate SQL, code lookups, notes, anything
  unusual). The full tool-use loop, where the model plans its own calls.

Routing is two-stage. Plain rules handle the obvious cases in microseconds;
only questions the rules aren't sure about pay for a Haiku call (~0.7-1.4 s
measured). A wrong route is recoverable by design: the fixed plans only
fire on narrow, clearly-matched questions, and everything else falls
through to the general agent, which can answer anything the fast paths can.
"""

from __future__ import annotations

import json
import re

from src.config import FAST_MODEL, make_client, response_text

ROUTES = ("beneficiary_risk", "policy_only", "agent")

BENE_ID_RE = re.compile(r"\b[0-9A-Fa-f]{16}\b")

_RISK_WORDS = re.compile(r"\b(risk|score|predict\w*|driv\w*|shap|why|likel\w*|probabilit\w*|tier)\b", re.I)
_POLICY_WORDS = re.compile(r"\b(polic\w*|guideline\w*|guidance|underwriting|threshold\w*|criteria|recommend\w*)\b", re.I)
# Words that mean the question needs claims data or other tools, which the
# fixed plans don't fetch. Their presence sends the question to the agent
# (or, if ambiguous, to the Haiku router).
_DATA_WORDS = re.compile(
    r"\b(how many|count|average|mean|median|total|sum|percent\w*|per year|trend|compare|"
    r"note\w*|code\w*|icd|hcpcs|cpt|drug\w*|prescri\w*|rx|state|county|list|top \d+)\b", re.I)

ROUTER_SYSTEM = """You route questions for an insurance claims assistant. Pick exactly one route:

- beneficiary_risk: the question names ONE beneficiary ID and asks about that person's predicted risk score, what drives it, and/or what underwriting policy says to do for them. Nothing else.
- policy_only: the question asks only what the underwriting guidelines or policy say, about no specific beneficiary and needing no claims data.
- agent: anything else, including claims statistics, counts, codes, claim notes, comparisons, several beneficiaries, or anything you are unsure about.

When in doubt, choose agent."""

ROUTER_SCHEMA = {
    "type": "object",
    "properties": {"route": {"type": "string", "enum": list(ROUTES)}},
    "required": ["route"],
    "additionalProperties": False,
}


def extract_beneficiary_ids(question: str) -> list[str]:
    return sorted({m.upper() for m in BENE_ID_RE.findall(question)})


def rule_route(question: str) -> str | None:
    """Return a route when the rules are confident, else None."""
    ids = extract_beneficiary_ids(question)
    has_data_words = bool(_DATA_WORDS.search(question))
    if len(ids) > 1:
        return "agent"
    if len(ids) == 1 and _RISK_WORDS.search(question) and not has_data_words:
        return "beneficiary_risk"
    if not ids and _POLICY_WORDS.search(question) and not has_data_words and not _RISK_WORDS.search(question):
        return "policy_only"
    return None


def llm_route(question: str, api_key: str | None = None, client=None) -> tuple[str, object]:
    """Ask Haiku, with structured output so the answer is always one of the
    three routes. Thinking off and effort low: this is a classification, and
    every token of thinking is latency the user waits for."""
    client = client or make_client(api_key)
    response = client.messages.create(
        model=FAST_MODEL,
        max_tokens=64,
        thinking={"type": "disabled"},
        output_config={"effort": "low", "format": {"type": "json_schema", "schema": ROUTER_SCHEMA}},
        system=ROUTER_SYSTEM,
        messages=[{"role": "user", "content": question}],
    )
    try:
        route = json.loads(response_text(response))["route"]
    except (ValueError, KeyError, TypeError):
        route = "agent"
    if route not in ROUTES:
        route = "agent"
    # A beneficiary route without exactly one ID can't run its fixed plan.
    if route == "beneficiary_risk" and len(extract_beneficiary_ids(question)) != 1:
        route = "agent"
    return route, response


def route_question(question: str, api_key: str | None = None, client=None) -> tuple[str, str, object | None]:
    """(route, decided_by, llm_response_or_None)."""
    route = rule_route(question)
    if route is not None:
        return route, "rules", None
    route, response = llm_route(question, api_key, client)
    return route, "haiku", response
