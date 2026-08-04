"""Phase 12: tool-selection accuracy evaluation for Phase 9's agent.

Unlike retrieval_eval.py and groundedness_eval.py, NO manual validation
substitute is used here - see docs/DECISIONS.md for why. Retrieval
accuracy could be checked against ground truth we authored; groundedness
could be judged by manually applying the rubric to real note text. Tool
selection is different: the "expected_tools" label below IS our own
judgment about what a well-designed agent should do, so having the same
person manually declare "yes, that's what I'd expect" is circular, not
validation. This harness genuinely requires the live agent loop
(run_agent(), Phase 9) to produce an actual independent trace to check
the labels against. Until ANTHROPIC_API_KEY is available and this is
run, tool-selection accuracy is an unmeasured gap - stated plainly rather
than papered over with a fake proxy.

Test cases include two drawn directly from already-validated real traces
(Phase 9's CHF combine example, Phase 10's risk+SHAP+policy combine
example) rather than invented from scratch, since those specific
question/tool-sequence pairs are already known to produce a correct,
grounded final answer when executed manually.
"""

from __future__ import annotations

import os
import sys

from src.agent.agent import run_agent

# (question, expected_tools) - expected_tools is the set of tool names
# that SHOULD be called at least once to answer correctly.
EVAL_SET = [
    (
        "What does our underwriting guidance say about CHF readmission risk?",
        {"search_reference_docs"},
    ),
    (
        "How many inpatient claims does beneficiary 00013D2EFD8E45D1 have?",
        {"query_claims_db"},
    ),
    (
        "What's the predicted high-cost risk for beneficiary 35F495900193DFA9?",
        {"predict_risk"},
    ),
    (
        "What's driving beneficiary 35F495900193DFA9's risk score?",
        {"predict_risk", "get_feature_importance"},
    ),
    (
        # Drawn from the real validated Phase 9 trace.
        "Beneficiary 35F495900193DFA9 has had multiple hospital stays for CHF. "
        "What does our underwriting guidance say about CHF readmission risk, and "
        "does this beneficiary's claim history match that risk profile?",
        {"query_claims_db", "search_reference_docs"},
    ),
    (
        # Drawn from the real validated Phase 10 trace.
        "What's the risk score for beneficiary 35F495900193DFA9, what's driving it, "
        "and what does underwriting policy say we should do about that tier?",
        {"predict_risk", "get_feature_importance", "search_reference_docs"},
    ),
]


def evaluate() -> list[dict]:
    results = []
    for question, expected_tools in EVAL_SET:
        result = {"question": question, "expected_tools": sorted(expected_tools)}
        if os.environ.get("ANTHROPIC_API_KEY"):
            trace = run_agent(question)["trace"]
            called_tools = {step["tool"] for step in trace}
            result["called_tools"] = sorted(called_tools)
            result["correct"] = expected_tools.issubset(called_tools)
        results.append(result)
    return results


if __name__ == "__main__":
    results = evaluate()
    if not os.environ.get("ANTHROPIC_API_KEY"):
        print("No ANTHROPIC_API_KEY set - this harness has not been run.")
        print("Tool-selection accuracy is an unmeasured gap (see docs/DECISIONS.md ADR-037),")
        print("not something a manual proxy can substitute for.\n")
        for r in results:
            print(f"- {r['question'][:80]}...  expected: {r['expected_tools']}")
        sys.exit(0)

    correct = sum(r["correct"] for r in results)
    print(f"Tool-selection accuracy: {correct}/{len(results)}")
    for r in results:
        status = "PASS" if r["correct"] else "FAIL"
        print(f"[{status}] {r['question'][:80]}")
        print(f"       expected: {r['expected_tools']}, called: {r['called_tools']}")
