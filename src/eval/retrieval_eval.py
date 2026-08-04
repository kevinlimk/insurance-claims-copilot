"""Phase 12: retrieval accuracy evaluation for Phase 8's RAG pipeline.

Fully automated, no LLM needed - ground truth is known by construction
(we authored the guideline docs, so we know which section should answer
each labeled test question). This is the strongest evaluation in this
phase precisely because it doesn't depend on an LLM judge's own
reliability; everything else in Phase 12 (groundedness, tool selection)
is comparatively softer.

Two metrics:
  - doc_accuracy@k: did the correct DOCUMENT appear anywhere in the top-k
    results? (robust - doesn't care which section within the doc)
  - section_accuracy@1: did the exact expected SECTION rank first?
    (stricter - this is what actually reaches the LLM's context if only
    the top-1 result were used)

Also includes negative (should-refuse) cases, to evaluate Phase 8's
distance-threshold short-circuit (ADR-028) - a query with no correct
document is graded on whether it correctly triggers the no-match
response, not on retrieval rank.
"""

from __future__ import annotations

import sys

from src.rag.retrieve import NO_MATCH_DISTANCE_THRESHOLD, retrieve

# (query, expected_doc or None for should-refuse, expected_section or None)
EVAL_SET = [
    ("When should a CHF patient be flagged for case management?",
     "chf_readmission_risk", "Recommended Action"),
    ("What are the CHF readmission risk criteria?",
     "chf_readmission_risk", "Risk Criteria"),
    ("What tier is a beneficiary in if their cost is very high?",
     "high_cost_claimant_management", "Risk Tiers"),
    ("How often should a diabetic beneficiary have an outpatient visit?",
     "diabetes_chronic_care_management", "Monitoring Expectations"),
    ("What should happen if someone is readmitted to the hospital multiple times?",
     "inpatient_readmission_review_policy", None),
    ("What's the relationship between the risk model and the cost tiers?",
     "high_cost_claimant_management", "Relationship to the Risk Model"),
    ("When should a diabetic patient be escalated for care management outreach?",
     "diabetes_chronic_care_management", "Escalation Criteria"),
    ("What's the review process for a beneficiary with repeat inpatient admissions?",
     "inpatient_readmission_review_policy", "Review Process"),
    ("Why does CHF matter for readmission risk?",
     "chf_readmission_risk", None),
    ("What are the criteria for reviewing a beneficiary's inpatient history in general?",
     "inpatient_readmission_review_policy", "Review Criteria"),
    # Should-refuse cases (ADR-028): no document should be a confident match.
    ("What is the copay for an MRI of the knee?", None, None),
    ("What's the weather forecast for tomorrow?", None, None),
]


def evaluate(k: int = 3) -> dict:
    results = []
    for query, expected_doc, expected_section in EVAL_SET:
        chunks = retrieve(query, k=k)
        top_distance = chunks[0]["distance"]
        would_refuse = top_distance > NO_MATCH_DISTANCE_THRESHOLD

        if expected_doc is None:
            correct = would_refuse
            results.append({
                "query": query, "type": "should_refuse", "correct": correct,
                "top_distance": round(top_distance, 3),
            })
            continue

        docs_in_topk = [c["metadata"]["doc_title"] for c in chunks]
        doc_names_in_topk = [c["id"].split("::")[0] for c in chunks]
        doc_hit = expected_doc in doc_names_in_topk

        section_hit = None
        if expected_section is not None:
            top_id = chunks[0]["id"]
            section_hit = top_id == f"{expected_doc}::{expected_section}"

        results.append({
            "query": query, "type": "retrieval", "correct": doc_hit,
            "doc_hit_at_k": doc_hit, "section_hit_at_1": section_hit,
            "top_result": chunks[0]["id"], "top_distance": round(top_distance, 3),
            "would_incorrectly_refuse": would_refuse,
        })

    retrieval_results = [r for r in results if r["type"] == "retrieval"]
    refuse_results = [r for r in results if r["type"] == "should_refuse"]
    section_graded = [r for r in retrieval_results if r["section_hit_at_1"] is not None]

    summary = {
        "doc_accuracy_at_k": sum(r["doc_hit_at_k"] for r in retrieval_results) / len(retrieval_results),
        "section_accuracy_at_1": (
            sum(r["section_hit_at_1"] for r in section_graded) / len(section_graded)
            if section_graded else None
        ),
        "refuse_accuracy": (
            sum(r["correct"] for r in refuse_results) / len(refuse_results)
            if refuse_results else None
        ),
        "n_retrieval_cases": len(retrieval_results),
        "n_refuse_cases": len(refuse_results),
    }
    return {"summary": summary, "results": results}


if __name__ == "__main__":
    report = evaluate()
    print("=== Retrieval Evaluation ===\n")
    for r in report["results"]:
        status = "PASS" if r["correct"] else "FAIL"
        print(f"[{status}] ({r['type']}) {r['query']}")
        if r["type"] == "retrieval":
            print(f"       top result: {r['top_result']} (distance={r['top_distance']})")
        else:
            print(f"       top distance: {r['top_distance']}")
    print("\n=== Summary ===")
    for k, v in report["summary"].items():
        print(f"{k}: {v}")

    if report["summary"]["doc_accuracy_at_k"] < 1.0 or report["summary"]["refuse_accuracy"] < 1.0:
        sys.exit(1)
