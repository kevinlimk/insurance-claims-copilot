"""Clean raw CMS DE-SynPUF CSVs into typed Parquet files in data/processed/.

Key data quirks handled here (see README/commit message for the full story):
  - Chronic condition flags (SP_CHF, SP_DIABETES, ...) are coded 1=yes/2=no,
    not 1/0 - remapped to real booleans so they aren't accidentally truthy.
  - BENE_DEATH_DT blank means "alive," not missing data - kept as a nullable
    date, never imputed.
  - Dates arrive as YYYYMMDD integers.
  - Diagnosis/procedure/HCPCS codes are spread across up to 10-45 mostly-
    blank columns per claim - consolidated into single list-valued columns.
  - Everything is read as raw strings first; alphanumeric IDs like provider
    number "2600GD" would be corrupted by pandas' default type inference.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd

RAW_DIR = Path(__file__).resolve().parents[2] / "data" / "raw"
PROCESSED_DIR = Path(__file__).resolve().parents[2] / "data" / "processed"

CHRONIC_COND_COLS = [
    "SP_ALZHDMTA",
    "SP_CHF",
    "SP_CHRNKIDN",
    "SP_CNCR",
    "SP_COPD",
    "SP_DEPRESSN",
    "SP_DIABETES",
    "SP_ISCHMCHT",
    "SP_OSTEOPRS",
    "SP_RA_OA",
    "SP_STRKETIA",
]

BENE_AMOUNT_COLS = [
    "MEDREIMB_IP", "BENRES_IP", "PPPYMT_IP",
    "MEDREIMB_OP", "BENRES_OP", "PPPYMT_OP",
    "MEDREIMB_CAR", "BENRES_CAR", "PPPYMT_CAR",
]

BENE_MONTH_COLS = [
    "BENE_HI_CVRAGE_TOT_MONS", "BENE_SMI_CVRAGE_TOT_MONS",
    "BENE_HMO_CVRAGE_TOT_MONS", "PLAN_CVRG_MOS_NUM",
]


def _parse_yyyymmdd(series: pd.Series) -> pd.Series:
    return pd.to_datetime(series, format="%Y%m%d", errors="coerce")


def _consolidate_codes(df: pd.DataFrame, prefix: str, max_n: int, min_n: int = 1) -> pd.Series:
    """Collapse `{prefix}_{min_n}`..`{prefix}_{max_n}` into one list-per-row column."""
    cols = [f"{prefix}_{i}" for i in range(min_n, max_n + 1) if f"{prefix}_{i}" in df.columns]
    sub = df[cols]
    return sub.apply(lambda row: [v for v in row if pd.notna(v) and v != ""], axis=1)


def load_beneficiary() -> pd.DataFrame:
    frames = []
    for year, fname in [
        (2008, "DE1_0_2008_Beneficiary_Summary_File_Sample_1.csv"),
        (2009, "DE1_0_2009_Beneficiary_Summary_File_Sample_1.csv"),
        (2010, "DE1_0_2010_Beneficiary_Summary_File_Sample_1.csv"),
    ]:
        df = pd.read_csv(RAW_DIR / fname, dtype=str, keep_default_na=False, na_values=[""])
        df["year"] = year
        frames.append(df)
    df = pd.concat(frames, ignore_index=True)

    df["BENE_BIRTH_DT"] = _parse_yyyymmdd(df["BENE_BIRTH_DT"])
    df["BENE_DEATH_DT"] = _parse_yyyymmdd(df["BENE_DEATH_DT"])  # NaT = alive

    for col in CHRONIC_COND_COLS:
        df[col] = df[col].map({"1": True, "2": False})

    for col in BENE_AMOUNT_COLS:
        df[col] = df[col].astype(float)

    for col in BENE_MONTH_COLS:
        df[col] = df[col].astype(int)

    return df


def load_claims(fname: str, date_cols: list[str], amount_cols: list[str]) -> pd.DataFrame:
    df = pd.read_csv(RAW_DIR / fname, dtype=str, keep_default_na=False, na_values=[""])

    for col in date_cols:
        df[col] = _parse_yyyymmdd(df[col])

    for col in amount_cols:
        df[col] = df[col].astype(float)

    # ICD9_PRCDR_CD_2..6 are, empirically, ~99% actual diagnosis codes
    # mislabeled as procedure fields in CMS's synthetic data (verified by
    # cross-checking against the ICD-9 reference tables - see
    # docs/DECISIONS.md). Only slot 1 is a reliable procedure code, so it's
    # kept separately; slots 2-6 are folded into diagnosis_codes where they
    # actually belong instead of being presented as procedure data.
    df["diagnosis_codes"] = _consolidate_codes(df, "ICD9_DGNS_CD", 10)
    df["procedure_codes"] = _consolidate_codes(df, "ICD9_PRCDR_CD", max_n=1)
    mislabeled_dx = _consolidate_codes(df, "ICD9_PRCDR_CD", min_n=2, max_n=6)
    df["diagnosis_codes"] = [a + b for a, b in zip(df["diagnosis_codes"], mislabeled_dx)]

    hcpcs_max = 45 if "HCPCS_CD_45" in df.columns else 13
    df["hcpcs_codes"] = _consolidate_codes(df, "HCPCS_CD", hcpcs_max)

    drop_cols = [c for c in df.columns if c.startswith(("ICD9_DGNS_CD_", "ICD9_PRCDR_CD_", "HCPCS_CD_"))]
    df = df.drop(columns=drop_cols)
    return df


def load_inpatient() -> pd.DataFrame:
    return load_claims(
        "DE1_0_2008_to_2010_Inpatient_Claims_Sample_1.csv",
        date_cols=["CLM_FROM_DT", "CLM_THRU_DT", "CLM_ADMSN_DT", "NCH_BENE_DSCHRG_DT"],
        amount_cols=[
            "CLM_PMT_AMT", "NCH_PRMRY_PYR_CLM_PD_AMT", "CLM_PASS_THRU_PER_DIEM_AMT",
            "NCH_BENE_IP_DDCTBL_AMT", "NCH_BENE_PTA_COINSRNC_LBLTY_AM",
            "NCH_BENE_BLOOD_DDCTBL_LBLTY_AM",
        ],
    )


def load_outpatient() -> pd.DataFrame:
    return load_claims(
        "DE1_0_2008_to_2010_Outpatient_Claims_Sample_1.csv",
        date_cols=["CLM_FROM_DT", "CLM_THRU_DT"],
        amount_cols=[
            "CLM_PMT_AMT", "NCH_PRMRY_PYR_CLM_PD_AMT", "NCH_BENE_BLOOD_DDCTBL_LBLTY_AM",
            "NCH_BENE_PTB_DDCTBL_AMT", "NCH_BENE_PTB_COINSRNC_AMT",
        ],
    )


def load_rx() -> pd.DataFrame:
    df = pd.read_csv(
        RAW_DIR / "DE1_0_2008_to_2010_Prescription_Drug_Events_Sample_1.csv",
        dtype=str, keep_default_na=False, na_values=[""],
    )
    df["SRVC_DT"] = _parse_yyyymmdd(df["SRVC_DT"])
    for col in ["QTY_DSPNSD_NUM", "DAYS_SUPLY_NUM", "PTNT_PAY_AMT", "TOT_RX_CST_AMT"]:
        df[col] = df[col].astype(float)
    return df


def summarize(name: str, df: pd.DataFrame) -> None:
    print(f"\n=== {name} ===")
    print(f"shape: {df.shape}")
    null_pct = (df.isna().mean() * 100).round(1)
    interesting = null_pct[null_pct > 0].sort_values(ascending=False)
    if len(interesting):
        print(f"columns with nulls (%):\n{interesting.to_string()}")
    else:
        print("no nulls")


def main() -> None:
    PROCESSED_DIR.mkdir(parents=True, exist_ok=True)

    datasets = {
        "beneficiary": load_beneficiary(),
        "inpatient": load_inpatient(),
        "outpatient": load_outpatient(),
        "rx": load_rx(),
    }

    for name, df in datasets.items():
        summarize(name, df)
        out_path = PROCESSED_DIR / f"{name}.parquet"
        df.to_parquet(out_path, index=False)
        print(f"-> wrote {out_path}")


if __name__ == "__main__":
    sys.exit(main())
