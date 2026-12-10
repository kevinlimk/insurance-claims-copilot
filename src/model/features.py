"""Feature construction for the high-cost-claimant risk model (Phase 10).

Shared between training (build_features(con) for the full population) and
inference (build_features(con, desynpuf_ids=[...]) for one beneficiary),
so the exact same logic produces both - a model trained on one feature
definition and served with a different one silently drifting is a classic
way for a risk model to quietly stop matching what it was validated on.

Leakage avoidance (see docs/DECISIONS.md): every feature is drawn from
2008-2009 only; the target (built in train.py) is 2010 cost alone. A
beneficiary must have a 2010 beneficiary-summary record to be included,
confirming they were alive going into the outcome period rather than
trivially "low cost" because they died first.
"""

from __future__ import annotations

import duckdb
import pandas as pd

CHRONIC_COND_COLS = [
    "SP_ALZHDMTA", "SP_CHF", "SP_CHRNKIDN", "SP_CNCR", "SP_COPD",
    "SP_DEPRESSN", "SP_DIABETES", "SP_ISCHMCHT", "SP_OSTEOPRS",
    "SP_RA_OA", "SP_STRKETIA",
]

FEATURE_COLUMNS = ["age", "sex_male"] + [c.lower() for c in CHRONIC_COND_COLS] + [
    "ip_claims_08_09", "ip_cost_08_09", "op_claims_08_09", "op_cost_08_09",
]


def build_features(con: duckdb.DuckDBPyConnection, desynpuf_ids: list[str] | None = None) -> pd.DataFrame:
    # IDs are bound as a query parameter, never interpolated into the SQL
    # text. They arrive from the agent (i.e. from LLM output), and an
    # earlier f-string version allowed a crafted ID to break out of the
    # string literal and run COPY ... TO on the risk-model tools'
    # connection - see docs/DECISIONS.md ADR-040.
    id_filter = ""
    params: list = []
    if desynpuf_ids is not None:
        id_filter = "AND b09.DESYNPUF_ID = ANY(?)"
        params = [list(desynpuf_ids)]

    chronic_select = ", ".join(f"b09.{c} AS {c.lower()}" for c in CHRONIC_COND_COLS)

    query = f"""
        WITH bene_2009 AS (
            SELECT * FROM beneficiary WHERE year = 2009
        ),
        bene_2010 AS (
            SELECT DISTINCT DESYNPUF_ID FROM beneficiary WHERE year = 2010
        ),
        prior_ip AS (
            SELECT DESYNPUF_ID,
                   COUNT(*) AS ip_claims_08_09,
                   SUM(CLM_PMT_AMT) AS ip_cost_08_09
            FROM inpatient WHERE CLM_FROM_DT < DATE '2010-01-01'
            GROUP BY 1
        ),
        prior_op AS (
            SELECT DESYNPUF_ID,
                   COUNT(*) AS op_claims_08_09,
                   SUM(CLM_PMT_AMT) AS op_cost_08_09
            FROM outpatient WHERE CLM_FROM_DT < DATE '2010-01-01'
            GROUP BY 1
        )
        SELECT
            b09.DESYNPUF_ID AS desynpuf_id,
            2009 - EXTRACT(year FROM b09.BENE_BIRTH_DT) AS age,
            CASE WHEN b09.BENE_SEX_IDENT_CD = '1' THEN 1 ELSE 0 END AS sex_male,
            {chronic_select},
            COALESCE(pi.ip_claims_08_09, 0) AS ip_claims_08_09,
            COALESCE(pi.ip_cost_08_09, 0.0) AS ip_cost_08_09,
            COALESCE(po.op_claims_08_09, 0) AS op_claims_08_09,
            COALESCE(po.op_cost_08_09, 0.0) AS op_cost_08_09
        FROM bene_2009 b09
        JOIN bene_2010 b10 ON b09.DESYNPUF_ID = b10.DESYNPUF_ID
        LEFT JOIN prior_ip pi ON b09.DESYNPUF_ID = pi.DESYNPUF_ID
        LEFT JOIN prior_op po ON b09.DESYNPUF_ID = po.DESYNPUF_ID
        WHERE 1=1 {id_filter}
        ORDER BY b09.DESYNPUF_ID
    """
    df = con.execute(query, params).df()
    for col in [c.lower() for c in CHRONIC_COND_COLS]:
        df[col] = df[col].astype(int)
    return df


def build_target(con: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    """2010-only total cost per beneficiary, and the derived high-cost label
    (>= 90th percentile of the 2010 cost distribution)."""
    query = """
        WITH cost_2010 AS (
            SELECT DESYNPUF_ID, CLM_PMT_AMT AS cost FROM inpatient WHERE CLM_FROM_DT >= DATE '2010-01-01'
            UNION ALL
            SELECT DESYNPUF_ID, CLM_PMT_AMT AS cost FROM outpatient WHERE CLM_FROM_DT >= DATE '2010-01-01'
            UNION ALL
            SELECT DESYNPUF_ID, TOT_RX_CST_AMT AS cost FROM rx WHERE SRVC_DT >= DATE '2010-01-01'
        ),
        bene_2010 AS (
            SELECT DISTINCT DESYNPUF_ID AS desynpuf_id FROM beneficiary WHERE year = 2010
        )
        SELECT b.desynpuf_id, COALESCE(SUM(c.cost), 0.0) AS cost_2010
        FROM bene_2010 b
        LEFT JOIN cost_2010 c ON b.desynpuf_id = c.DESYNPUF_ID
        GROUP BY 1
        ORDER BY 1
    """
    df = con.sql(query).df()
    threshold = df["cost_2010"].quantile(0.90)
    df["high_cost"] = (df["cost_2010"] >= threshold).astype(int)
    return df, threshold
