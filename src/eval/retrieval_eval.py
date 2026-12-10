"""Retrieval accuracy evaluation for the RAG pipeline (Phase 12, expanded
in ADR-045).

Fully automated, no LLM needed - ground truth is known by construction
(we authored the guideline docs, so we know which section should answer
each labeled question). The labeled set lives in
`src/eval/datasets/retrieval.jsonl` and is split in two:

  - dev:  used to choose the out-of-scope distance threshold
          (`python -m src.eval.retrieval_eval --tune`).
  - test: never used for tuning. Its numbers are the honest estimate of
          how retrieval behaves on questions we didn't tune on.

Metrics per split:
  - doc_accuracy_at_k: the correct DOCUMENT appears in the top-k results
    (what matters most: all k chunks go to the LLM).
  - section_accuracy_at_1 / section_recall_at_k: the exact expected
    SECTION ranks first / appears anywhere in the top k.
  - refuse_accuracy: out-of-scope questions correctly trigger the
    no-match short-circuit (ADR-028).
  - false_refusal_rate: in-scope questions wrongly refused.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from src.rag.retrieve import NO_MATCH_DISTANCE_THRESHOLD, retrieve

DATASET_PATH = Path(__file__).resolve().parent / "datasets" / "retrieval.jsonl"


def load_dataset(split: str | None = None) -> list[dict]:
    rows = [json.loads(line) for line in DATASET_PATH.read_text().splitlines() if line.strip()]
    return [r for r in rows if split is None or r["split"] == split]


def run_queries(rows: list[dict], k: int = 3) -> list[dict]:
    results = []
    for row in rows:
        chunks = retrieve(row["query"], k=k)
        doc_ids = [c["id"].split("::")[0] for c in chunks]
        expected_id = f"{row['expected_doc']}::{row['expected_section']}"
        results.append({
            **row,
            "type": "should_refuse" if row["expected_doc"] is None else "retrieval",
            "top_result": chunks[0]["id"],
            "top_distance": round(chunks[0]["distance"], 3),
            "doc_hit_at_k": row["expected_doc"] in doc_ids if row["expected_doc"] else None,
            "section_hit_at_1": chunks[0]["id"] == expected_id if row["expected_section"] else None,
            "section_hit_at_k": expected_id in [c["id"] for c in chunks] if row["expected_section"] else None,
        })
    return results


def _mean(values: list) -> float | None:
    values = [v for v in values if v is not None]
    return sum(values) / len(values) if values else None


def summarize(results: list[dict], threshold: float = NO_MATCH_DISTANCE_THRESHOLD) -> dict:
    in_scope = [r for r in results if r["type"] == "retrieval"]
    out_scope = [r for r in results if r["type"] == "should_refuse"]
    return {
        "doc_accuracy_at_k": _mean([r["doc_hit_at_k"] for r in in_scope]),
        "section_accuracy_at_1": _mean([r["section_hit_at_1"] for r in in_scope]),
        "section_recall_at_k": _mean([r["section_hit_at_k"] for r in in_scope]),
        "refuse_accuracy": _mean([r["top_distance"] > threshold for r in out_scope]),
        "false_refusal_rate": _mean([r["top_distance"] > threshold for r in in_scope]),
        "n_retrieval_cases": len(in_scope),
        "n_refuse_cases": len(out_scope),
    }


def tune_threshold(results: list[dict]) -> dict:
    """Pick the cutoff with the fewest mistakes (wrong refusals + wrong
    accepts) on the given results; among ties, the midpoint of the widest
    gap, so the cutoff sits as far as possible from both groups."""
    in_d = sorted(r["top_distance"] for r in results if r["type"] == "retrieval")
    out_d = sorted(r["top_distance"] for r in results if r["type"] == "should_refuse")
    points = sorted(set(in_d + out_d))
    candidates = [(a + b) / 2 for a, b in zip(points, points[1:])]

    def errors(t: float) -> int:
        return sum(d > t for d in in_d) + sum(d <= t for d in out_d)

    def margin(t: float) -> float:
        return min(abs(d - t) for d in points)

    best = min(candidates, key=lambda t: (errors(t), -margin(t)))
    return {
        "threshold": round(best, 3),
        "errors": errors(best),
        "max_in_scope_distance": max(in_d),
        "min_out_of_scope_distance": min(out_d),
    }


def evaluate(k: int = 3, split: str | None = None) -> dict:
    results = run_queries(load_dataset(split), k=k)
    by_split = {
        s: summarize([r for r in results if r["split"] == s])
        for s in sorted({r["split"] for r in results})
    }
    return {"summary": summarize(results), "by_split": by_split, "results": results}


def _print_report(report: dict) -> None:
    print("=== Retrieval Evaluation ===\n")
    for r in report["results"]:
        if r["type"] == "retrieval":
            status = "PASS" if r["doc_hit_at_k"] and r["top_distance"] <= NO_MATCH_DISTANCE_THRESHOLD else "FAIL"
            section = "" if r["section_hit_at_1"] is None else f" section@1={'Y' if r['section_hit_at_1'] else 'N'}"
            print(f"[{status}] ({r['split']}) {r['query']}")
            print(f"       top: {r['top_result']} (distance={r['top_distance']}){section}")
        else:
            status = "PASS" if r["top_distance"] > NO_MATCH_DISTANCE_THRESHOLD else "FAIL"
            print(f"[{status}] ({r['split']}, should refuse) {r['query']}")
            print(f"       top distance: {r['top_distance']}")
    print(f"\nThreshold: {NO_MATCH_DISTANCE_THRESHOLD}")
    for split, summary in report["by_split"].items():
        print(f"\n=== {split} ===")
        for key, value in summary.items():
            print(f"{key}: {round(value, 3) if isinstance(value, float) else value}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--tune", action="store_true", help="choose the refusal threshold on the dev split")
    args = parser.parse_args()

    if args.tune:
        dev = run_queries(load_dataset("dev"))
        print("Tuned on dev split:", tune_threshold(dev))
        sys.exit(0)

    report = evaluate()
    _print_report(report)
    test = report["by_split"].get("test", report["summary"])
    if test["doc_accuracy_at_k"] < 1.0:
        sys.exit(1)
