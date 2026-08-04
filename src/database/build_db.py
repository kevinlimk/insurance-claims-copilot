"""Build a DuckDB database from the cleaned Parquet files - the SQL tool
backend Phase 9's agent will query against.

Design: the core claim tables keep their list-valued diagnosis/procedure/
HCPCS columns as loaded (compact, fine for pandas/Python consumers), but
are also exploded into normalized one-row-per-code junction tables
(`inpatient_diagnoses`, `outpatient_hcpcs`, etc.). An LLM-generated SQL
query is far more likely to get a simple join right than DuckDB's LIST/
UNNEST functions used inline, so the junction tables - not the list
columns - are the intended query surface for the agent.

Rebuilt fresh on every run (the .duckdb file is deleted first) so it's
always a deterministic function of the current Parquet files, never
stale, hand-edited state.
"""

from __future__ import annotations

import sys
from pathlib import Path

import duckdb

PROCESSED_DIR = Path(__file__).resolve().parents[2] / "data" / "processed"
DB_PATH = PROCESSED_DIR / "insurance_claims.duckdb"

CORE_TABLES = [
    "beneficiary", "inpatient", "outpatient", "rx",
    "icd9_diagnosis", "icd9_procedure", "hcpcs",
]

# (source table, list column, junction table name, code column name)
JUNCTIONS = [
    ("inpatient", "diagnosis_codes", "inpatient_diagnoses", "diagnosis_code"),
    ("inpatient", "procedure_codes", "inpatient_procedures", "procedure_code"),
    ("inpatient", "hcpcs_codes", "inpatient_hcpcs", "hcpcs_code"),
    ("outpatient", "diagnosis_codes", "outpatient_diagnoses", "diagnosis_code"),
    ("outpatient", "hcpcs_codes", "outpatient_hcpcs", "hcpcs_code"),
]


def main() -> None:
    if DB_PATH.exists():
        DB_PATH.unlink()

    con = duckdb.connect(str(DB_PATH))

    for name in CORE_TABLES:
        path = PROCESSED_DIR / f"{name}.parquet"
        con.execute(f"CREATE TABLE {name} AS SELECT * FROM read_parquet('{path}')")
        print(f"[table] {name}")

    notes_path = PROCESSED_DIR / "claim_notes.parquet"
    if notes_path.exists():
        con.execute(f"CREATE TABLE claim_notes AS SELECT * FROM read_parquet('{notes_path}')")
        print("[table] claim_notes")
    else:
        print("[skip] claim_notes.parquet not found - run Phase 5 first if needed")

    for source, list_col, junction_name, code_col in JUNCTIONS:
        con.execute(f"""
            CREATE TABLE {junction_name} AS
            SELECT CLM_ID AS claim_id, DESYNPUF_ID AS desynpuf_id, UNNEST({list_col}) AS {code_col}
            FROM {source}
            WHERE len({list_col}) > 0
        """)
        print(f"[junction] {junction_name}")

    con.execute("""
        CREATE VIEW total_cost_per_beneficiary AS
        WITH ip_cost AS (
            SELECT DESYNPUF_ID AS desynpuf_id, SUM(CLM_PMT_AMT) AS inpatient_cost
            FROM inpatient GROUP BY 1
        ),
        op_cost AS (
            SELECT DESYNPUF_ID AS desynpuf_id, SUM(CLM_PMT_AMT) AS outpatient_cost
            FROM outpatient GROUP BY 1
        ),
        rx_cost AS (
            SELECT DESYNPUF_ID AS desynpuf_id, SUM(TOT_RX_CST_AMT) AS rx_cost
            FROM rx GROUP BY 1
        )
        SELECT
            b.desynpuf_id,
            COALESCE(ip_cost.inpatient_cost, 0) AS inpatient_cost,
            COALESCE(op_cost.outpatient_cost, 0) AS outpatient_cost,
            COALESCE(rx_cost.rx_cost, 0) AS rx_cost,
            COALESCE(ip_cost.inpatient_cost, 0)
                + COALESCE(op_cost.outpatient_cost, 0)
                + COALESCE(rx_cost.rx_cost, 0) AS total_cost
        FROM (SELECT DISTINCT DESYNPUF_ID AS desynpuf_id FROM beneficiary) b
        LEFT JOIN ip_cost ON b.desynpuf_id = ip_cost.desynpuf_id
        LEFT JOIN op_cost ON b.desynpuf_id = op_cost.desynpuf_id
        LEFT JOIN rx_cost ON b.desynpuf_id = rx_cost.desynpuf_id
    """)
    print("[view] total_cost_per_beneficiary")

    con.close()
    print(f"\nDone. Database at {DB_PATH}")


if __name__ == "__main__":
    sys.exit(main())
