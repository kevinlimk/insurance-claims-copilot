"""Parse raw ICD-9-CM and HCPCS reference files into typed Parquet lookups.

Both source files are fixed-width text, and neither's real column layout
was fully trustworthy from documentation alone - verified against actual
file content before writing the parsers below (see docs/DECISIONS.md).

  - ICD-9-CM (DX = diagnosis, SG = procedure/surgery): a 5-character code
    field followed immediately by the description. Same layout for both
    files despite diagnosis codes typically being 4-5 chars and procedure
    codes 3-4.
  - HCPCS: CMS's own published record-layout doc places the code at
    position 1-5, but the actual distributed text file has it 3 characters
    further in, with an undocumented field packed immediately after it
    before the description starts (which *does* match the documented
    position, 12-91). Extracted via a regex for the real code pattern
    (one letter + four digits) rather than trusting the fixed offset.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pandas as pd

RAW_DIR = Path(__file__).resolve().parents[2] / "data" / "raw"
PROCESSED_DIR = Path(__file__).resolve().parents[2] / "data" / "processed"

HCPCS_CODE_RE = re.compile(r"\s*([A-Z]\d{4})")


def parse_icd9(path: Path) -> pd.DataFrame:
    rows = []
    with open(path, encoding="latin-1") as f:
        for line in f:
            code = line[:5].strip()
            description = line[5:].strip()
            if code:
                rows.append((code, description))
    return pd.DataFrame(rows, columns=["code", "description"])


def parse_hcpcs(path: Path) -> pd.DataFrame:
    rows = []
    with open(path, encoding="latin-1") as f:
        for line in f:
            match = HCPCS_CODE_RE.match(line[:11])
            if not match:
                continue
            code = match.group(1)
            long_desc = line[11:91].strip()
            short_desc = line[91:119].strip()
            rows.append((code, long_desc, short_desc))
    return pd.DataFrame(rows, columns=["code", "long_description", "short_description"])


def report_coverage(name: str, claim_codes: pd.Series, reference_codes: set[str]) -> None:
    used = set(claim_codes.explode().dropna().unique())
    used.discard("")
    matched = used & reference_codes
    pct = len(matched) / len(used) * 100 if used else 0
    print(f"{name}: {len(matched)}/{len(used)} distinct codes used in claims resolve ({pct:.1f}%)")


def report_hcpcs_coverage(claim_codes: pd.Series, reference_codes: set[str]) -> None:
    """HCPCS coverage, broken out by whether a miss is an all-numeric CPT
    (Level I) code - correctly excluded from this reference for copyright
    reasons, not a real gap - versus a genuine alphanumeric Level II miss
    (most likely explained by 16 years of code churn between this claims
    data (2010) and the current reference file (2026))."""
    used = {c for c in claim_codes.explode().dropna().unique() if c != ""}
    missing = used - reference_codes
    cpt_like = {c for c in missing if c.isdigit()}
    real_gap = missing - cpt_like
    matched_pct = (len(used) - len(missing)) / len(used) * 100 if used else 0
    print(
        f"Outpatient HCPCS codes: {len(used) - len(missing)}/{len(used)} resolve ({matched_pct:.1f}%); "
        f"of the {len(missing)} misses, {len(cpt_like)} ({len(cpt_like)/len(missing):.1%}) are CPT Level I "
        f"codes correctly excluded, leaving {len(real_gap)} ({len(real_gap)/len(missing):.1%}) genuine "
        f"Level II gaps"
    )


def main() -> None:
    PROCESSED_DIR.mkdir(parents=True, exist_ok=True)

    icd9_dx = parse_icd9(RAW_DIR / "icd9" / "CMS28_DESC_LONG_DX.txt")
    icd9_sg = parse_icd9(RAW_DIR / "icd9" / "CMS28_DESC_LONG_SG.txt")
    hcpcs = parse_hcpcs(RAW_DIR / "hcpcs" / "HCPC2026_JUL_ANWEB_06172026.txt")

    print(f"icd9 diagnosis codes: {len(icd9_dx)}")
    print(f"icd9 procedure codes: {len(icd9_sg)}")
    print(f"hcpcs codes: {len(hcpcs)}")

    icd9_dx.to_parquet(PROCESSED_DIR / "icd9_diagnosis.parquet", index=False)
    icd9_sg.to_parquet(PROCESSED_DIR / "icd9_procedure.parquet", index=False)
    hcpcs.to_parquet(PROCESSED_DIR / "hcpcs.parquet", index=False)
    print(f"-> wrote icd9_diagnosis.parquet, icd9_procedure.parquet, hcpcs.parquet")

    print("\n--- coverage against cleaned claims data ---")
    ip = pd.read_parquet(PROCESSED_DIR / "inpatient.parquet")
    op = pd.read_parquet(PROCESSED_DIR / "outpatient.parquet")

    dx_ref = set(icd9_dx["code"])
    sg_ref = set(icd9_sg["code"])
    hcpcs_ref = set(hcpcs["code"])

    all_diagnosis = pd.concat([ip["diagnosis_codes"], op["diagnosis_codes"]], ignore_index=True)
    report_coverage("Diagnosis codes (inpatient+outpatient)", all_diagnosis, dx_ref)
    report_coverage("Inpatient procedure codes", ip["procedure_codes"], sg_ref)
    report_coverage("Inpatient HCPCS codes", ip["hcpcs_codes"], hcpcs_ref)
    report_hcpcs_coverage(op["hcpcs_codes"], hcpcs_ref)


if __name__ == "__main__":
    sys.exit(main())
