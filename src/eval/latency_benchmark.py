"""Measure answer latency for one question, several ways (ADR-076).

    python -m src.eval.latency_benchmark --runs 5
    python -m src.eval.latency_benchmark --runs 5 --modes agent_loop

Modes:
- evidence_panel: the no-LLM part (risk score, SHAP, claims summary), live
  model vs precomputed table. This is the "dashboard" latency.
- agent_loop: the general tool-use agent (run_agent), now with prompt
  caching, non-streamed. Comparable with the pre-change baseline.
- copilot_cold: the full new path (router -> fixed plan -> one streamed
  call) with the answer cache bypassed. Reports time to first token too.
- copilot_cached: the same question again with the answer cache on.

Spends real API money for every mode except evidence_panel (~$0.01-0.03
per LLM run). Results print as JSON; pass --out to save a summary.
"""

from __future__ import annotations

import argparse
import json
import statistics
import time
from datetime import datetime, timezone
from pathlib import Path

DEMO_QUESTION = (
    "What's the risk score for beneficiary 35F495900193DFA9, what's driving it, and what does "
    "underwriting policy say we should do about that tier?"
)
DEMO_ID = "35F495900193DFA9"


def _pct(values, q):
    values = sorted(v for v in values if v is not None)
    if not values:
        return None
    k = min(len(values) - 1, max(0, round(q * (len(values) - 1))))
    return round(values[k], 3)


def _summary(rows: list[dict]) -> dict:
    out = {"runs": len(rows)}
    for key in ("latency_s", "ttft_s", "llm_calls", "input_tokens", "cache_read_input_tokens", "output_tokens"):
        vals = [r.get(key) for r in rows if r.get(key) is not None]
        if vals:
            out[key] = {"p50": _pct(vals, 0.5), "min": round(min(vals), 3), "max": round(max(vals), 3),
                        "mean": round(statistics.mean(vals), 3)}
    return out


def _row(result: dict) -> dict:
    u = result["usage"]
    return {"latency_s": result["latency_s"], "ttft_s": result.get("ttft_s"), "llm_calls": u["llm_calls"],
            "input_tokens": u["input_tokens"], "cache_read_input_tokens": u.get("cache_read_input_tokens", 0),
            "output_tokens": u["output_tokens"], "route": result.get("route"),
            "tools": [s["tool"] for s in result["trace"]]}


def bench_evidence_panel(runs: int) -> dict:
    from src.agent.fast_path import _claims_sql
    from src.agent.tools import query_claims_db
    from src.model.predict import get_feature_importance, predict_risk

    out = {}
    for label, use_cache in (("live_model", False), ("precomputed", True)):
        predict_risk(DEMO_ID, use_cache=use_cache)  # warm (model load / cache load)
        get_feature_importance(DEMO_ID, use_cache=use_cache)
        times = []
        for _ in range(max(runs, 20)):
            t = time.perf_counter()
            predict_risk(DEMO_ID, use_cache=use_cache)
            get_feature_importance(DEMO_ID, top_n=8, use_cache=use_cache)
            for sql in _claims_sql(DEMO_ID):
                query_claims_db(sql)
            times.append((time.perf_counter() - t) * 1000)
        out[label] = {"p50_ms": _pct(times, 0.5), "p95_ms": _pct(times, 0.95), "runs": len(times)}
    return out


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--modes", default="evidence_panel,agent_loop,copilot_cold,copilot_cached")
    parser.add_argument("--question", default=DEMO_QUESTION)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()

    from src.agent.copilot import warm_up

    warm_up()
    report = {"question": args.question, "at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "modes": {}}
    for mode in args.modes.split(","):
        if mode == "evidence_panel":
            report["modes"][mode] = bench_evidence_panel(args.runs)
            print(mode, json.dumps(report["modes"][mode]), flush=True)
            continue
        rows = []
        for i in range(args.runs):
            if mode == "agent_loop":
                from src.agent.agent import run_agent

                result = run_agent(args.question)
            elif mode == "copilot_cold":
                from src.agent.copilot import answer

                result = answer(args.question, use_cache=False)
            elif mode == "copilot_cached":
                from src.agent.copilot import answer

                if i == 0:
                    answer(args.question, use_cache=True)  # make sure the entry exists
                result = answer(args.question, use_cache=True)
            else:
                raise SystemExit(f"unknown mode {mode}")
            rows.append(_row(result))
            print(mode, i, json.dumps(rows[-1]), flush=True)
        report["modes"][mode] = {"summary": _summary(rows), "runs": rows}
        print(mode, "SUMMARY", json.dumps(report["modes"][mode]["summary"]), flush=True)

    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(report, indent=2))
        print(f"Wrote {args.out}")


if __name__ == "__main__":
    main()
