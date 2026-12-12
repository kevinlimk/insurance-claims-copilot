"""The front door for a question: answer cache -> router -> cheapest path
that can answer it, streamed (ADR-070 to ADR-075).

    for kind, payload in answer_stream(question):
        ...  # ("route", {...}), ("tool", step), ("text", delta),
             # ("discard_text", None), ("done", result)

answer() is the blocking version. run_agent() in agent.py still exists and
is what the evals use to test the general agent on its own.
"""

from __future__ import annotations

import time

from src.agent import answer_cache
from src.agent.agent import add_usage, iter_agent, new_usage
from src.agent.fast_path import run_beneficiary_risk, run_policy_only
from src.agent.router import route_question
from src.config import make_client


def warm_up() -> None:
    """Load everything with a cold-start cost once, at process start, not on
    the first user's question: the precomputed risk table (~0.7 s), the
    embedding model (~2.5 s on first retrieval), the tool schemas."""
    import anthropic  # noqa: F401 - the SDK import alone is ~0.5 s

    from src.agent.tools import build_tool_schemas, search_reference_docs
    from src.model import precompute

    precompute.lookup("0" * 16)
    build_tool_schemas()
    search_reference_docs("warm up")


def answer_stream(question: str, api_key: str | None = None, use_cache: bool = True):
    started = time.perf_counter()

    if use_cache:
        cached = answer_cache.get(question)
        if cached is not None:
            cached = {**cached, "cache_hit": True,
                      "original_latency_s": cached.get("latency_s"),
                      "latency_s": round(time.perf_counter() - started, 3)}
            cached["ttft_s"] = cached["latency_s"]
            yield ("route", {"route": cached.get("route"), "decided_by": "answer_cache"})
            for step in cached["trace"]:
                yield ("tool", step)
            yield ("text", cached["answer"])
            yield ("done", cached)
            return

    client = make_client(api_key)
    usage = new_usage()
    route, decided_by, router_response = route_question(question, client=client)
    if router_response is not None:
        add_usage(usage, router_response)
    route_s = round(time.perf_counter() - started, 3)
    yield ("route", {"route": route, "decided_by": decided_by, "route_s": route_s})

    if route == "beneficiary_risk":
        events = run_beneficiary_risk(question, client, started, usage)
    elif route == "policy_only":
        events = run_policy_only(question, client, started, usage)
    else:
        events = _agent_with_router_usage(question, api_key, usage)

    for kind, payload in events:
        if kind == "done":
            payload.update(route=route, routed_by=decided_by, route_s=route_s, cache_hit=False)
            payload["latency_s"] = round(time.perf_counter() - started, 2)
            if route == "agent" and payload.get("ttft_s") is not None:
                payload["ttft_s"] = round(payload["ttft_s"] + route_s, 2)  # agent clock starts after routing
            if use_cache:
                answer_cache.put(question, payload)
        yield (kind, payload)


def _agent_with_router_usage(question, api_key, router_usage):
    for kind, payload in iter_agent(question, api_key=api_key, stream=True):
        if kind == "done":
            for key, value in router_usage.items():
                if key == "stop_reasons":
                    payload["usage"]["stop_reasons"] = value + payload["usage"].get("stop_reasons", [])
                else:
                    payload["usage"][key] = payload["usage"].get(key, 0) + value
        yield (kind, payload)


def answer(question: str, api_key: str | None = None, use_cache: bool = True) -> dict:
    for kind, payload in answer_stream(question, api_key, use_cache):
        if kind == "done":
            return payload
    raise RuntimeError("answer_stream ended without a result")
