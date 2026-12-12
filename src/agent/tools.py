"""Tool definitions and dispatch functions for the agentic layer (Phase 9).

Four tools: `search_reference_docs` (Phase 8's RAG loop), `query_claims_db`
(Phase 6's DuckDB store), and `predict_risk`/`get_feature_importance`
(Phase 10's risk model). Feature importance is its own separate tool,
deliberately - see docs/DECISIONS.md ADR-012: if a user asks "what's
driving this risk score," the agent must call get_feature_importance
(real computed SHAP values) rather than narrate a guess from eyeballing
predict_risk's output.

Tool descriptions are what the model actually uses to decide when to
call each tool (see docs/DECISIONS.md on tool-use vs. fine-tuning) - kept
specific and mutually exclusive rather than vague, and the SQL tool's
description includes the real schema so the model isn't guessing at
table/column names.
"""

from __future__ import annotations

import functools

import duckdb

from src.agent.guardrails import run_query_with_timeout, validate_sql
from src.model.predict import get_feature_importance, predict_risk
import re

from src.rag.retrieve import NO_MATCH_DISTANCE_THRESHOLD, NO_MATCH_MESSAGE, retrieve
from src.rag.retrieve import search_claim_notes

from src.config import DB_PATH

# This tool executes arbitrary agent-generated SQL text directly against a
# real database file. read_only=True (Phase 9) turned out NOT to be
# sufficient on its own - see docs/DECISIONS.md ADR-036 for how COPY
# actually exfiltrated the full beneficiary table to disk despite it.
# guardrails.py adds the additional layers (external-access disabled,
# statement allowlist, query timeout) verified to close that gap.
MAX_ROWS = 200


def _schema_description() -> str:
    con = duckdb.connect(str(DB_PATH), read_only=True)
    tables = con.sql("SELECT table_name FROM information_schema.tables ORDER BY 1").fetchall()
    lines = []
    for (table_name,) in tables:
        cols = con.sql(f"""
            SELECT column_name, data_type FROM information_schema.columns
            WHERE table_name = '{table_name}' ORDER BY ordinal_position
        """).fetchall()
        col_str = ", ".join(f"{c} {t}" for c, t in cols)
        lines.append(f"- {table_name}({col_str})")
    con.close()
    return "\n".join(lines)


def query_claims_db(sql: str) -> dict:
    """Execute a read-only SQL query against the claims database."""
    validate_sql(sql)
    con = duckdb.connect(str(DB_PATH), read_only=True, config={"enable_external_access": False})
    try:
        columns, rows = run_query_with_timeout(con, sql)
        truncated = len(rows) > MAX_ROWS
        rows = rows[:MAX_ROWS]
    finally:
        con.close()
    return {"columns": columns, "rows": rows, "row_count": len(rows), "truncated": truncated}


def search_reference_docs(query: str, k: int = 3) -> dict:
    """Return the guideline passages closest to the query, with no LLM step.

    This used to run Phase 8's full RAG loop (retrieve, then ask Claude to
    write an answer) and hand the agent the chunks, the whole RAG prompt and
    that answer. The agent is itself an LLM that reads the passages and
    writes the final answer, so the inner call was a second paid model call
    per search, ~4 s of latency, duplicated tokens, and spend that
    run_agent()'s usage counter never saw. Measured in ADR-054.

    The out-of-scope short-circuit stays: if nothing is close enough, the
    agent is told so instead of being handed irrelevant passages.
    """
    chunks = retrieve(query, k=k)
    if not chunks or chunks[0]["distance"] > NO_MATCH_DISTANCE_THRESHOLD:
        return {
            "query": query,
            "chunks": [],
            "answer": NO_MATCH_MESSAGE,
            "generation_method": "no_match_threshold_short_circuit",
        }
    return {
        "query": query,
        "chunks": [
            {
                "id": c["id"],
                "doc_title": c["metadata"].get("doc_title"),
                "section": c["metadata"].get("section"),
                "distance": round(c["distance"], 3),
                "text": c["text"],
            }
            for c in chunks
        ],
    }


_CODE_LIKE_RE = re.compile(r"^[A-Za-z0-9.]{3,7}$")
MAX_CODE_MATCHES = 10


def lookup_code(query: str) -> dict:
    """Decode an ICD-9-CM diagnosis/procedure or HCPCS code, or find codes
    whose description mentions a keyword (ADR-046). Parameterized and on a
    locked-down connection, like every other tool."""
    query = (query or "").strip()
    if not query or len(query) > 100:
        raise ValueError("query must be a code or a keyword of 1-100 characters.")
    con = duckdb.connect(str(DB_PATH), read_only=True, config={"enable_external_access": False})
    try:
        tables = [
            ("icd9_diagnosis", "ICD-9-CM diagnosis", "description"),
            ("icd9_procedure", "ICD-9-CM procedure", "description"),
            ("hcpcs", "HCPCS Level II", "long_description"),
        ]
        matches = []
        if _CODE_LIKE_RE.match(query) and any(ch.isdigit() for ch in query):
            code = query.replace(".", "").upper()
            for table, system, desc_col in tables:
                for c, d in con.execute(f"SELECT code, {desc_col} FROM {table} WHERE code = ?", [code]).fetchall():
                    matches.append({"code_system": system, "code": c, "description": d})
            mode = "exact_code"
        else:
            for table, system, desc_col in tables:
                rows = con.execute(
                    f"SELECT code, {desc_col} FROM {table} WHERE {desc_col} ILIKE ? ORDER BY code LIMIT ?",
                    [f"%{query}%", MAX_CODE_MATCHES],
                ).fetchall()
                matches += [{"code_system": system, "code": c, "description": d} for c, d in rows]
            mode = "description_keyword"
    finally:
        con.close()
    return {"query": query, "mode": mode, "matches": matches[: MAX_CODE_MATCHES * 3]}


TOOL_DISPATCH = {
    "query_claims_db": lambda args: query_claims_db(args["sql"]),
    "search_reference_docs": lambda args: search_reference_docs(args["query"]),
    "predict_risk": lambda args: predict_risk(args["desynpuf_id"]),
    "get_feature_importance": lambda args: get_feature_importance(args["desynpuf_id"]),
    "lookup_code": lambda args: lookup_code(args["query"]),
    "search_claim_notes": lambda args: search_claim_notes(args["query"], args.get("desynpuf_id")),
}


@functools.cache
def build_tool_schemas() -> list[dict]:
    """Built once per process. The SQL tool's description embeds the live
    schema, which used to be re-queried on every question; it is also part
    of the prompt-cache prefix, so it must be byte-identical every time
    (ADR-073). Callers must not mutate the returned list."""
    return [
        {
            "name": "query_claims_db",
            "description": (
                "Run a read-only SQL query (DuckDB dialect) against the structured claims "
                "database. Use for questions about specific beneficiaries, claims, or aggregate "
                "statistics (counts, sums, thresholds) - not for conceptual or policy questions. "
                "Prefer the junction tables (inpatient_diagnoses, outpatient_hcpcs, etc.) over "
                "the list-valued columns on the main tables when filtering by diagnosis/procedure/"
                "HCPCS code - they're a simple join instead of a list function. "
                "The beneficiary table has ONE ROW PER BENEFICIARY PER YEAR (2008, 2009, 2010 "
                "stacked, see the `year` column): use COUNT(DISTINCT DESYNPUF_ID) to count people, "
                "or filter to a single year.\n\n"
                f"Schema:\n{_schema_description()}"
            ),
            "input_schema": {
                "type": "object",
                "properties": {"sql": {"type": "string", "description": "A read-only SQL query."}},
                "required": ["sql"],
            },
        },
        {
            "name": "search_reference_docs",
            "description": (
                "Semantic search over the underwriting guideline corpus (CHF readmission risk, "
                "high-cost claimant management, diabetes chronic care, general inpatient "
                "readmission review). Use for conceptual, policy, or threshold questions - not for "
                "looking up a specific beneficiary's data."
            ),
            "input_schema": {
                "type": "object",
                "properties": {"query": {"type": "string", "description": "A natural-language question."}},
                "required": ["query"],
            },
        },
        {
            "name": "predict_risk",
            "description": (
                "Predict the probability that a specific beneficiary's next-year cost will land "
                "in the high-cost tier (>=90th percentile), from a classical model trained on "
                "prior-year demographics/chronic conditions/utilization. Use when asked for a risk "
                "score, prediction, or likelihood for a specific beneficiary - not for historical "
                "facts (use query_claims_db) or policy thresholds (use search_reference_docs)."
            ),
            "input_schema": {
                "type": "object",
                "properties": {"desynpuf_id": {"type": "string", "description": "The beneficiary's DESYNPUF_ID."}},
                "required": ["desynpuf_id"],
            },
        },
        {
            "name": "get_feature_importance",
            "description": (
                "Return the real computed SHAP feature attribution behind a specific "
                "beneficiary's predict_risk score - i.e. what actually drove the model's output. "
                "Use whenever asked WHY a risk score is what it is, or what's DRIVING it. Never "
                "guess or narrate an explanation for a risk score without calling this tool first."
            ),
            "input_schema": {
                "type": "object",
                "properties": {"desynpuf_id": {"type": "string", "description": "The beneficiary's DESYNPUF_ID."}},
                "required": ["desynpuf_id"],
            },
        },
        {
            "name": "lookup_code",
            "description": (
                "Decode a medical code into plain English, or find codes by keyword. Covers ICD-9-CM "
                "diagnosis codes (e.g. 4280 or 428.0), ICD-9-CM procedure codes and HCPCS Level II "
                "codes. Use it to explain codes that appear in query_claims_db results, or to find "
                "which codes to filter on (e.g. 'heart failure'). Not for beneficiary data or policy."
            ),
            "input_schema": {
                "type": "object",
                "properties": {"query": {"type": "string", "description": "A code, or a keyword to search descriptions for."}},
                "required": ["query"],
            },
        },
        {
            "name": "search_claim_notes",
            "description": (
                "Semantic search over free-text claim notes written by adjusters, clinical reviewers "
                "and case managers (a small synthetic pilot set of 30 notes). Use for questions about "
                "what the notes say, e.g. documented follow-up needs or reviewer comments, optionally "
                "for one beneficiary. Not for structured facts like counts, dates or amounts (use "
                "query_claims_db) and not for policy (use search_reference_docs)."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "What to look for in the notes."},
                    "desynpuf_id": {"type": "string", "description": "Optional: only this beneficiary's notes."},
                },
                "required": ["query"],
            },
        },
    ]
