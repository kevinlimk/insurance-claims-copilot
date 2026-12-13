"""Sample claims, decode their codes, and build grounding-constrained
prompts for synthetic claim note generation (Phase 5).

Design (see docs/DECISIONS.md ADR-011 and the ADR added alongside this
file): the LLM may vary style/tone/persona but must not introduce facts
beyond the decoded structured fields it's given. This is what makes the
resulting notes usable as Phase 12 evaluation ground truth later - we
know exactly what each note was supposed to reflect.

This script only does sampling, decoding, and prompt construction - all
deterministic, reusable pipeline logic with no LLM call in it. If
ANTHROPIC_API_KEY is set, `call_api()` generates notes directly. If not,
prompts are written to data/processed/claim_note_prompts.jsonl for
generation by another means (see docs/DECISIONS.md ADR-023 for how the
first 30-note pilot batch was produced without an API key, via
src/generation/merge_pilot_notes.py).
"""

from __future__ import annotations

import json
import random
import sys
from pathlib import Path

import pandas as pd

from src.config import CLAUDE_MODEL, get_api_key, make_client, response_text

PROCESSED_DIR = Path(__file__).resolve().parents[2] / "data" / "processed"
PROMPTS_PATH = PROCESSED_DIR / "claim_note_prompts.jsonl"

RANDOM_SEED = 42
N_CLAIMS = 30

PERSONAS = [
    "a claims adjuster writing a brief internal note",
    "a clinical reviewer summarizing the claim for utilization review",
    "a case manager documenting the claim for care coordination follow-up",
]

PROMPT_TEMPLATE = """You are {persona}. Write a short note (2-4 sentences) documenting the claim below, in the style appropriate to that role.

Beneficiary: {age}-year-old {sex}, chronic conditions on file: {chronic_conditions}
Claim type: {claim_type}
Dates: {date_range}
Diagnosis: {diagnosis_desc}
{procedure_line}Payment amount: ${payment_amt:,.2f}

Hard constraint: you may vary tone, phrasing, and level of clinical detail, but you must NOT introduce any diagnosis, procedure, date, or fact that is not given above. Do not invent additional clinical history, complications, or outcomes. If information seems incomplete, write around it naturally rather than filling the gap with invented detail."""


def load_reference_lookups() -> dict[str, dict[str, str]]:
    dx = pd.read_parquet(PROCESSED_DIR / "icd9_diagnosis.parquet")
    sg = pd.read_parquet(PROCESSED_DIR / "icd9_procedure.parquet")
    hcpcs = pd.read_parquet(PROCESSED_DIR / "hcpcs.parquet")
    return {
        "diagnosis": dict(zip(dx["code"], dx["description"])),
        "procedure": dict(zip(sg["code"], sg["description"])),
        "hcpcs": dict(zip(hcpcs["code"], hcpcs["long_description"])),
    }


def describe_codes(codes: list[str], lookup: dict[str, str]) -> list[str]:
    return [lookup.get(c, f"[unknown code {c}]") for c in codes if c]


CHRONIC_COND_COLS = [
    "SP_ALZHDMTA", "SP_CHF", "SP_CHRNKIDN", "SP_CNCR", "SP_COPD",
    "SP_DEPRESSN", "SP_DIABETES", "SP_ISCHMCHT", "SP_OSTEOPRS",
    "SP_RA_OA", "SP_STRKETIA",
]
CHRONIC_COND_LABELS = {
    "SP_ALZHDMTA": "Alzheimer's/dementia", "SP_CHF": "congestive heart failure",
    "SP_CHRNKIDN": "chronic kidney disease", "SP_CNCR": "cancer",
    "SP_COPD": "COPD", "SP_DEPRESSN": "depression", "SP_DIABETES": "diabetes",
    "SP_ISCHMCHT": "ischemic heart disease", "SP_OSTEOPRS": "osteoporosis",
    "SP_RA_OA": "rheumatoid/osteoarthritis", "SP_STRKETIA": "stroke/TIA",
}


def sample_claims(n: int, seed: int) -> list[dict]:
    rng = random.Random(seed)
    lookups = load_reference_lookups()

    bene = pd.read_parquet(PROCESSED_DIR / "beneficiary.parquet")
    ip = pd.read_parquet(PROCESSED_DIR / "inpatient.parquet")
    op = pd.read_parquet(PROCESSED_DIR / "outpatient.parquet")

    n_ip = n // 2
    n_op = n - n_ip
    ip_sample = ip.sample(n=n_ip, random_state=seed).to_dict("records")
    op_sample = op.sample(n=n_op, random_state=seed).to_dict("records")

    claims = []
    for claim_type, records, date_cols in [
        ("inpatient", ip_sample, ("CLM_ADMSN_DT", "NCH_BENE_DSCHRG_DT")),
        ("outpatient", op_sample, ("CLM_FROM_DT", "CLM_THRU_DT")),
    ]:
        for rec in records:
            bene_row = bene[bene["DESYNPUF_ID"] == rec["DESYNPUF_ID"]]
            bene_row = bene_row[bene_row["year"] == rec[date_cols[0]].year] if pd.notna(rec[date_cols[0]]) else bene_row
            bene_row = bene_row.iloc[0] if len(bene_row) else bene.iloc[0]

            chronic = [CHRONIC_COND_LABELS[c] for c in CHRONIC_COND_COLS if bene_row.get(c)]
            age = rec[date_cols[0]].year - bene_row["BENE_BIRTH_DT"].year if pd.notna(rec[date_cols[0]]) else None
            sex = "male" if bene_row["BENE_SEX_IDENT_CD"] == "1" else "female"

            diagnosis_desc = describe_codes(rec["diagnosis_codes"][:3], lookups["diagnosis"])
            procedure_desc = (
                describe_codes(rec["procedure_codes"], lookups["procedure"])
                if claim_type == "inpatient" else []
            )
            hcpcs_desc = describe_codes(rec["hcpcs_codes"][:3], lookups["hcpcs"])

            claims.append({
                "claim_id": rec["CLM_ID"],
                "desynpuf_id": rec["DESYNPUF_ID"],
                "claim_type": claim_type,
                "date_from": str(rec[date_cols[0]].date()) if pd.notna(rec[date_cols[0]]) else None,
                "date_to": str(rec[date_cols[1]].date()) if pd.notna(rec[date_cols[1]]) else None,
                "age": age,
                "sex": sex,
                "chronic_conditions": chronic,
                "diagnosis_desc": diagnosis_desc,
                "procedure_desc": procedure_desc,
                "hcpcs_desc": hcpcs_desc,
                "payment_amt": rec["CLM_PMT_AMT"],
            })

    rng.shuffle(claims)
    return claims


def build_prompt(claim: dict, persona_idx: int) -> str:
    procedure_line = (
        f"Procedure: {', '.join(claim['procedure_desc'])}\n" if claim["procedure_desc"] else ""
    )
    if claim["hcpcs_desc"]:
        procedure_line += f"Services (HCPCS): {', '.join(claim['hcpcs_desc'])}\n"

    return PROMPT_TEMPLATE.format(
        persona=PERSONAS[persona_idx % len(PERSONAS)],
        age=claim["age"] if claim["age"] is not None else "unknown age",
        sex=claim["sex"],
        chronic_conditions=", ".join(claim["chronic_conditions"]) or "none on file",
        claim_type=claim["claim_type"],
        date_range=f"{claim['date_from']} to {claim['date_to']}",
        diagnosis_desc="; ".join(claim["diagnosis_desc"]) or "none recorded",
        procedure_line=procedure_line,
        payment_amt=claim["payment_amt"],
    )


def call_api(prompt: str) -> str:

    client = make_client()
    response = client.messages.create(
        model=CLAUDE_MODEL,
        max_tokens=4000,  # thinking tokens count toward this cap (ADR-051)
        messages=[{"role": "user", "content": prompt}],
    )
    return response_text(response)


def main() -> None:
    PROCESSED_DIR.mkdir(parents=True, exist_ok=True)
    claims = sample_claims(N_CLAIMS, RANDOM_SEED)

    records = []
    for i, claim in enumerate(claims):
        prompt = build_prompt(claim, i)
        record = {**claim, "prompt": prompt, "prompt_version": "v1"}
        if get_api_key():
            record["note_text"] = call_api(prompt)
            record["generation_method"] = f"anthropic_api:{CLAUDE_MODEL}"
        records.append(record)

    with open(PROMPTS_PATH, "w") as f:
        for r in records:
            f.write(json.dumps(r, default=str) + "\n")

    n_with_notes = sum(1 for r in records if "note_text" in r)
    print(f"Wrote {len(records)} claim prompts to {PROMPTS_PATH}")
    if n_with_notes:
        print(f"{n_with_notes} notes generated via API")
    else:
        print("No API key set (ANTHROPIC_API_KEY or COPILOT_ANTHROPIC_API_KEY) - prompts written without notes. "
              "See docs/DECISIONS.md for how the initial pilot batch was generated instead.")


if __name__ == "__main__":
    sys.exit(main())
