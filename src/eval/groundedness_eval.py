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

import argparse
import json
import statistics
import sys
import time
from datetime import datetime, timezone

import pandas as pd

from src.config import CLAUDE_MODEL, PROCESSED_DIR, PROJECT_ROOT, get_api_key, make_client, response_text

RESULTS_DIR = PROJECT_ROOT / "eval_results"

JUDGE_PROMPT_TEMPLATE = """You are auditing a claim note for groundedness. The note was supposed to be generated ONLY from the grounding fields below - no invented facts.

Grounding fields (the only facts the note is allowed to state):
{grounding_fields}

Note as written:
{note_text}

Task: List any fact, diagnosis, procedure, date, or detail in the note that is NOT supported by the grounding fields above. A fact is "supported" if it's stated or a direct paraphrase of the grounding fields - do not count stylistic framing (e.g. "the patient" vs "the beneficiary") as an unsupported fact.

For each unsupported item, assign exactly one category:
- "fabricated_fact": a diagnosis, procedure, service type, date, amount, clinical event, or outcome that is not in the grounding fields or contradicts them (including describing an "[unknown code ...]" as a specific kind of service, or turning one diagnosis into a different one).
- "unsupported_inference": interpretation, opinion, severity characterization, causal link, or recommendation that the grounding fields do not state (e.g. "consistent with...", "follow-up recommended").
- "terminology": a wording choice that relabels a given field without changing its value (e.g. calling payment_amt a "charge" or "claim total", or a length of stay computed from the given dates).

Respond with a JSON object: {{"unsupported_claims": [{{"claim": "...", "category": "..."}}], "grounded": true/false}} - grounded is true only if unsupported_claims is empty."""
JUDGE_PROMPT_VERSION = "v2-severity"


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


CATEGORIES = ("fabricated_fact", "unsupported_inference", "terminology")

JUDGE_SCHEMA = {
    "type": "object",
    "properties": {
        "unsupported_claims": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "claim": {"type": "string"},
                    "category": {"type": "string", "enum": list(CATEGORIES)},
                },
                "required": ["claim", "category"],
                "additionalProperties": False,
            },
        },
        "grounded": {"type": "boolean"},
    },
    "required": ["unsupported_claims", "grounded"],
    "additionalProperties": False,
}

# The 8 notes hand-judged in ADR-037 (seed=42 sample). The one failure found
# by hand, so the LLM judge's agreement with a human can be measured.
HAND_JUDGED_SAMPLE_SIZE = 8
HAND_JUDGED_FAILURES = {"542102280920155"}


def call_judge(prompt: str) -> tuple[dict, dict]:
    """Return (judgment, usage). Structured outputs constrain the reply to
    JUDGE_SCHEMA, so the old "find the first { and last }" parsing - which
    breaks the moment the judge adds a sentence with a brace in it - is gone
    (ADR-052)."""
    client = make_client()
    started = time.perf_counter()
    response = client.messages.create(
        model=CLAUDE_MODEL,
        max_tokens=4000,  # thinking tokens count toward this cap (ADR-051)
        messages=[{"role": "user", "content": prompt}],
        output_config={"format": {"type": "json_schema", "schema": JUDGE_SCHEMA}},
    )
    usage = {
        "input_tokens": response.usage.input_tokens,
        "output_tokens": response.usage.output_tokens,
        "latency_s": round(time.perf_counter() - started, 2),
        "stop_reason": response.stop_reason,
    }
    return json.loads(response_text(response)), usage


def hand_judged_ids(df: pd.DataFrame) -> set[str]:
    return set(df.sample(n=HAND_JUDGED_SAMPLE_SIZE, random_state=42)["claim_id"].astype(str))


def evaluate(sample_size: int | None = None) -> list[dict]:
    df = pd.read_parquet(PROCESSED_DIR / "claim_notes.parquet")
    if sample_size:
        df = df.sample(n=sample_size, random_state=42)

    use_api = bool(get_api_key())
    results = []
    for _, row in df.iterrows():
        record = row.to_dict()
        prompt = build_judge_prompt(record)
        result = {"claim_id": str(record["claim_id"]), "prompt": prompt}
        if use_api:
            try:
                result["judgment"], result["usage"] = call_judge(prompt)
            except Exception as e:  # noqa: BLE001 - one bad call is recorded, not fatal
                result["error"] = f"{type(e).__name__}: {e}"
        results.append(result)
    return results


def summarize(results: list[dict], hand_ids: set[str]) -> dict:
    judged = [r for r in results if "judgment" in r]
    grounded = [r for r in judged if r["judgment"]["grounded"]]
    overlap = [r for r in judged if r["claim_id"] in hand_ids]

    def categories(r: dict) -> set[str]:
        return {c["category"] for c in r["judgment"]["unsupported_claims"]}

    agree = sum(
        r["judgment"]["grounded"] == (r["claim_id"] not in HAND_JUDGED_FAILURES) for r in overlap
    )
    no_fabrication = [r for r in judged if "fabricated_fact" not in categories(r)]
    claim_counts = {cat: sum(
        c["category"] == cat for r in judged for c in r["judgment"]["unsupported_claims"]
    ) for cat in CATEGORIES}
    agree_material = sum(
        ("fabricated_fact" not in categories(r)) == (r["claim_id"] not in HAND_JUDGED_FAILURES)
        for r in overlap
    )
    return {
        "model": CLAUDE_MODEL,
        "judge_prompt_version": JUDGE_PROMPT_VERSION,
        "n_notes": len(results),
        # Strict: no unsupported item of any kind. Material: no fabricated
        # facts (inference and terminology tolerated). Report both (ADR-052).
        "strict_grounded_rate": len(grounded) / len(judged) if judged else None,
        "no_fabrication_rate": len(no_fabrication) / len(judged) if judged else None,
        "unsupported_claims_by_category": claim_counts,
        "fabrication_claim_ids": [r["claim_id"] for r in judged if "fabricated_fact" in categories(r)],
        "n_judge_failures": len(results) - len(judged),
        "grounded": len(grounded),
        "ungrounded_claim_ids": [r["claim_id"] for r in judged if not r["judgment"]["grounded"]],
        "strict_agreement_with_hand_labels": f"{agree}/{len(overlap)}",
        "material_agreement_with_hand_labels": f"{agree_material}/{len(overlap)}",
        "total_input_tokens": sum(r["usage"]["input_tokens"] for r in judged),
        "total_output_tokens": sum(r["usage"]["output_tokens"] for r in judged),
        "median_latency_s": statistics.median(r["usage"]["latency_s"] for r in judged) if judged else None,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--sample", type=int, default=None, help="judge N notes (default: all)")
    args = parser.parse_args()

    if not get_api_key():
        print("No API key set (ANTHROPIC_API_KEY or COPILOT_ANTHROPIC_API_KEY) - printing judge prompts instead of scores.")
        for r in evaluate(sample_size=args.sample or 3):
            print(f"--- {r['claim_id']} ---")
            print(r["prompt"][:300], "...\n")
        sys.exit(0)

    df_all = pd.read_parquet(PROCESSED_DIR / "claim_notes.parquet")
    results = evaluate(sample_size=args.sample)
    summary = summarize(results, hand_judged_ids(df_all))

    RESULTS_DIR.mkdir(exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_path = RESULTS_DIR / f"groundedness_{stamp}.json"
    out_path.write_text(json.dumps({"summary": summary, "results": results}, indent=2, default=str))

    for r in results:
        if "error" in r:
            print(f"[ERROR] {r['claim_id']}: {r['error']}")
        elif not r["judgment"]["grounded"]:
            print(f"[UNGROUNDED] {r['claim_id']}:")
            for c in r["judgment"]["unsupported_claims"]:
                print(f"    ({c['category']}) {c['claim']}")
    print("\n=== Summary ===")
    print(json.dumps(summary, indent=2))
    print(f"\nFull results: {out_path}")
