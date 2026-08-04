"""Phase 12: groundedness evaluation for Phase 5's synthetic claim notes.

Unlike retrieval_eval.py, this genuinely needs an LLM judge (or a human
acting as one) - "does this note state any fact not present in its
grounding fields" isn't checkable by exact-match code, since the note is
free text that paraphrases the grounding data.

Same API-key-gated pattern as Phases 5/8/9: build_judge_prompt() is real,
reusable code; judge_note() calls the API when available. Without a key,
this was validated by scoring a sample directly (see docs/DECISIONS.md)
rather than left unverified.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pandas as pd

PROCESSED_DIR = Path(__file__).resolve().parents[2] / "data" / "processed"

JUDGE_PROMPT_TEMPLATE = """You are auditing a claim note for groundedness. The note was supposed to be generated ONLY from the grounding fields below - no invented facts.

Grounding fields (the only facts the note is allowed to state):
{grounding_fields}

Note as written:
{note_text}

Task: List any fact, diagnosis, procedure, date, or detail in the note that is NOT supported by the grounding fields above. A fact is "supported" if it's stated or a direct paraphrase of the grounding fields - do not count stylistic framing (e.g. "the patient" vs "the beneficiary") as an unsupported fact.

Respond with a JSON object: {{"unsupported_claims": [...], "grounded": true/false}} - grounded is true only if unsupported_claims is empty."""


def build_judge_prompt(claim_record: dict) -> str:
    grounding_fields = {
        "claim_type": claim_record["claim_type"],
        "age": claim_record["age"],
        "sex": claim_record["sex"],
        "chronic_conditions": claim_record["chronic_conditions"],
        "date_from": claim_record["date_from"],
        "date_to": claim_record["date_to"],
        "diagnosis_desc": claim_record["diagnosis_desc"],
        "procedure_desc": claim_record["procedure_desc"],
        "hcpcs_desc": claim_record["hcpcs_desc"],
        "payment_amt": claim_record["payment_amt"],
    }
    return JUDGE_PROMPT_TEMPLATE.format(
        grounding_fields=json.dumps(grounding_fields, indent=2, default=str),
        note_text=claim_record["note_text"],
    )


def call_judge(prompt: str) -> dict:
    import anthropic

    client = anthropic.Anthropic()
    response = client.messages.create(
        model="claude-sonnet-4-5",
        max_tokens=300,
        messages=[{"role": "user", "content": prompt}],
    )
    text = response.content[0].text
    start, end = text.find("{"), text.rfind("}") + 1
    return json.loads(text[start:end])


def evaluate(sample_size: int | None = None) -> dict:
    df = pd.read_parquet(PROCESSED_DIR / "claim_notes.parquet")
    if sample_size:
        df = df.sample(n=sample_size, random_state=42)

    results = []
    for _, row in df.iterrows():
        record = row.to_dict()
        prompt = build_judge_prompt(record)
        result = {"claim_id": record["claim_id"], "prompt": prompt}
        if os.environ.get("ANTHROPIC_API_KEY"):
            result["judgment"] = call_judge(prompt)
        results.append(result)
    return results


if __name__ == "__main__":
    results = evaluate(sample_size=5)
    if "judgment" in results[0]:
        grounded = sum(r["judgment"]["grounded"] for r in results)
        print(f"Grounded: {grounded}/{len(results)}")
        for r in results:
            print(f"  {r['claim_id']}: {r['judgment']}")
    else:
        print("No ANTHROPIC_API_KEY set - printing judge prompts instead of scores.")
        print("See docs/DECISIONS.md for how this was validated without one.\n")
        for r in results:
            print(f"--- {r['claim_id']} ---")
            print(r["prompt"][:300], "...\n")
