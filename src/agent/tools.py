"""Tool definitions and dispatch functions for the agentic layer (Phase 9).

Only two of the three planned tools are registered here:
`search_reference_docs` (Phase 8's RAG loop) and `query_claims_db`
(Phase 6's DuckDB store). The risk-model tool (`predict_risk`) is not
included - Phase 10 hasn't been built yet, and stubbing out a fake tool
would misrepresent what this system can actually do. Add it to TOOLS
once Phase 10 lands.

Tool descriptions are what the model actually uses to decide when to
call each tool (see docs/DECISIONS.md on tool-use vs. fine-tuning) - kept
specific and mutually exclusive rather than vague, and the SQL tool's
description includes the real schema so the model isn't guessing at
table/column names.
"""

from __future__ import annotations

from pathlib import Path

import duckdb

from src.rag.retrieve import answer as rag_answer

DB_PATH = Path(__file__).resolve().parents[2] / "data" / "processed" / "insurance_claims.duckdb"

# A read-only connection is a real, minimal safeguard, not a formality:
# this tool executes arbitrary agent-generated SQL text directly against
# a real database file. read_only=True blocks any write/DDL statement at
# the connection level regardless of what the agent generates. The fuller
# guardrail set (row limits, query timeouts, blocking expensive patterns)
# is Phase 11's job - this is the minimum that has to exist before this
# tool can be responsibly wired up at all.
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
    con = duckdb.connect(str(DB_PATH), read_only=True)
    try:
        result = con.sql(sql)
        columns = result.columns
        rows = result.limit(MAX_ROWS).fetchall()
    finally:
        con.close()
    return {"columns": columns, "rows": rows, "row_count": len(rows), "truncated": len(rows) == MAX_ROWS}


def search_reference_docs(query: str) -> dict:
    """Retrieve and answer from the underwriting guideline corpus (Phase 8's RAG loop)."""
    return rag_answer(query)


TOOL_DISPATCH = {
    "query_claims_db": lambda args: query_claims_db(args["sql"]),
    "search_reference_docs": lambda args: search_reference_docs(args["query"]),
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
                "HCPCS code - they're a simple join instead of a list function.\n\n"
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
    ]
