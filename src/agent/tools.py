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

import duckdb

from src.agent.guardrails import run_query_with_timeout, validate_sql
from src.model.predict import get_feature_importance, predict_risk
from src.rag.retrieve import answer as rag_answer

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


def search_reference_docs(query: str) -> dict:
    """Retrieve and answer from the underwriting guideline corpus (Phase 8's RAG loop)."""
    return rag_answer(query)


TOOL_DISPATCH = {
    "query_claims_db": lambda args: query_claims_db(args["sql"]),
    "search_reference_docs": lambda args: search_reference_docs(args["query"]),
    "predict_risk": lambda args: predict_risk(args["desynpuf_id"]),
    "get_feature_importance": lambda args: get_feature_importance(args["desynpuf_id"]),
}


def build_tool_schemas() -> list[dict]:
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
    ]
