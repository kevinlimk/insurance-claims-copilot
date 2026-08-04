"""Merge the pilot batch's manually-supplied note text into the claim
prompt records, producing the final grounding-manifest Parquet.

Used only for the initial ~30-note pilot batch generated without an
Anthropic API key (see docs/DECISIONS.md). Once ANTHROPIC_API_KEY is set,
generate_claim_notes.py populates note_text directly via call_api() and
this merge step isn't needed for future/larger batches.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pandas as pd

PROCESSED_DIR = Path(__file__).resolve().parents[2] / "data" / "processed"
PROMPTS_PATH = PROCESSED_DIR / "claim_note_prompts.jsonl"
NOTES_PATH = Path(sys.argv[1]) if len(sys.argv) > 1 else None


def main() -> None:
    if NOTES_PATH is None:
        print("Usage: python -m src.generation.merge_pilot_notes <notes.json>")
        sys.exit(1)

    with open(NOTES_PATH) as f:
        notes_by_claim_id = json.load(f)

    with open(PROMPTS_PATH) as f:
        records = [json.loads(line) for line in f]

    missing = [r["claim_id"] for r in records if str(r["claim_id"]) not in notes_by_claim_id]
    if missing:
        raise ValueError(f"No note supplied for claim_ids: {missing}")

    for r in records:
        r["note_text"] = notes_by_claim_id[str(r["claim_id"])]
        r["generation_method"] = "claude_interactive_session_pilot_batch"

    df = pd.DataFrame(records)
    out_path = PROCESSED_DIR / "claim_notes.parquet"
    df.to_parquet(out_path, index=False)
    print(f"Wrote {len(df)} claim notes to {out_path}")
    print(df[["claim_id", "claim_type", "generation_method"]].to_string(index=False))


if __name__ == "__main__":
    sys.exit(main())
