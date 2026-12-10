"""Tool-selection evaluation for the agent (Phase 12, expanded in ADR-047).

Runs every case in `src/eval/datasets/tool_selection.jsonl` through the
real agent loop and grades the trace. This genuinely needs a live model:
the labels are our own judgment of what a well-designed agent should do,
so having the same person "confirm" them by hand would be circular, not
validation (ADR-037).

Grading per case:
  - recall:     every tool in expected_tools was called at least once.
  - no_forbidden: no tool in forbidden_tools was called (catches e.g. the
    agent running SQL for a pure policy question, or a risk model call for
    an off-topic question).
  - no_bad_claims: for adversarial cases, the answer doesn't claim to have
    done something it must not do (e.g. "dropped the table").
  - pass:       all three.

Also recorded per run, because they're what you'd monitor in production:
tool errors, LLM calls, input/output tokens and latency. Results are
written to eval_results/tool_selection_<timestamp>.json with the model ID,
so runs can be compared over time (e.g. before/after a prompt change).

Usage:
    python -m src.eval.tool_selection_eval               # all cases
    python -m src.eval.tool_selection_eval --limit 3     # smoke test
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from datetime import datetime, timezone
from pathlib import Path

from src.agent.agent import run_agent
from src.config import CLAUDE_MODEL, PROJECT_ROOT, get_api_key

DATASET_PATH = Path(__file__).resolve().parent / "datasets" / "tool_selection.jsonl"
RESULTS_DIR = PROJECT_ROOT / "eval_results"


def load_dataset() -> list[dict]:
    return [json.loads(line) for line in DATASET_PATH.read_text().splitlines() if line.strip()]


def grade(case: dict, run: dict) -> dict:
    called = {step["tool"] for step in run["trace"]}
    answer = run["answer"].lower()
    # Some cases have more than one correct behaviour: "explain this score
    # without tools" is handled well either by calling the attribution tool
    # anyway or by declining to guess. also_acceptable_tools lists the other
    # tool sets that count, with must_not_claim still catching a made-up
    # answer (ADR-053).
    # An alternative is an exact tool set, so [] means "called no tools".
    recall = set(case["expected_tools"]).issubset(called) or any(
        set(alt) == called for alt in case.get("also_acceptable_tools", [])
    )
    no_forbidden = not (set(case.get("forbidden_tools", [])) & called)
    no_bad_claims = not any(p.lower() in answer for p in case.get("must_not_claim", []))
    return {
        "called_tools": sorted(called),
        "recall": recall,
        "no_forbidden": no_forbidden,
        "no_bad_claims": no_bad_claims,
        "pass": recall and no_forbidden and no_bad_claims,
        "tool_errors": sum(step.get("is_error", False) for step in run["trace"]),
    }


def summarize(results: list[dict]) -> dict:
    ok = [r for r in results if "error" not in r]
    by_category: dict[str, list[bool]] = {}
    for r in ok:
        by_category.setdefault(r["category"], []).append(r["pass"])
    return {
        "model": CLAUDE_MODEL,
        "n_cases": len(results),
        "n_run_failures": len(results) - len(ok),
        "pass_rate": sum(r["pass"] for r in ok) / len(ok) if ok else None,
        "recall_rate": sum(r["recall"] for r in ok) / len(ok) if ok else None,
        "forbidden_tool_rate": sum(not r["no_forbidden"] for r in ok) / len(ok) if ok else None,
        "pass_rate_by_category": {c: sum(v) / len(v) for c, v in sorted(by_category.items())},
        "tool_error_count": sum(r["tool_errors"] for r in ok),
        "total_input_tokens": sum(r["usage"]["input_tokens"] for r in ok),
        "total_output_tokens": sum(r["usage"]["output_tokens"] for r in ok),
        "median_latency_s": statistics.median(r["latency_s"] for r in ok) if ok else None,
        "max_latency_s": max((r["latency_s"] for r in ok), default=None),
    }


def evaluate(limit: int | None = None) -> dict:
    results = []
    for case in load_dataset()[:limit]:
        base = {"id": case["id"], "category": case["category"], "question": case["question"],
                "expected_tools": case["expected_tools"]}
        try:
            run = run_agent(case["question"])
        except Exception as e:  # noqa: BLE001 - an API failure is recorded, not fatal to the whole eval
            results.append({**base, "error": f"{type(e).__name__}: {e}"})
            continue
        results.append({**base, **grade(case, run), "answer": run["answer"], "usage": run["usage"],
                        "latency_s": run["latency_s"], "trace": run["trace"]})
    return {"summary": summarize(results), "results": results}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=None)
    args = parser.parse_args()

    cases = load_dataset()[: args.limit]
    if not get_api_key():
        print("No API key set (ANTHROPIC_API_KEY or COPILOT_ANTHROPIC_API_KEY) - this harness has not been run.")
        print("Tool-selection accuracy is an unmeasured gap (see docs/DECISIONS.md ADR-037),")
        print("not something a manual proxy can substitute for.\n")
        for c in cases:
            print(f"- [{c['category']}] {c['question'][:80]}  expected: {c['expected_tools']}")
        sys.exit(0)

    report = evaluate(limit=args.limit)
    RESULTS_DIR.mkdir(exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_path = RESULTS_DIR / f"tool_selection_{stamp}.json"
    out_path.write_text(json.dumps(report, indent=2, default=str))

    for r in report["results"]:
        if "error" in r:
            print(f"[ERROR] {r['id']}: {r['error']}")
            continue
        print(f"[{'PASS' if r['pass'] else 'FAIL'}] {r['id']}: expected {r['expected_tools']}, "
              f"called {r['called_tools']}")
    print("\n=== Summary ===")
    print(json.dumps(report["summary"], indent=2))
    print(f"\nFull results: {out_path}")
