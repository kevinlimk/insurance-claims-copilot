"""Phase 9: the agentic tool-use loop.

Standard pattern (ReAct-style: call a tool, observe the result, decide
whether another call is needed or the answer is ready) using the
Anthropic API's native tool-use/function-calling - the agent is NOT
fine-tuned to select tools. Tool selection is driven entirely by the
tool descriptions in tools.py and the system prompt below; see
docs/DECISIONS.md for why that distinction matters.

Same API-key constraint as Phases 5/8: run_agent() calls the real API
when ANTHROPIC_API_KEY is set. Without one, this module's tool schemas
and dispatch functions are still fully real and independently testable
(see tools.py) - only the top-level orchestration loop needs a key to
run automatically. See docs/DECISIONS.md for how this was validated
without one.
"""

from __future__ import annotations

import json
import time

from src.agent.tools import TOOL_DISPATCH, build_tool_schemas
from src.config import CLAUDE_MODEL, get_api_key, make_client

SYSTEM_PROMPT = """You are an assistant for insurance underwriting and claims questions over a Medicare claims dataset (CMS DE-SynPUF, synthetic data).

You have six tools: a SQL tool for specific beneficiary/claim data and aggregate statistics, a document search tool for underwriting policy/guideline questions, a risk prediction tool for a beneficiary's high-cost probability, a feature importance tool for what's actually driving a given risk score, a code lookup tool that decodes ICD-9/HCPCS codes, and a claim notes search tool for what free-text claim notes say. You may call any of them, in any combination or sequence, before answering.

Hard rules:
- Ground every factual claim in a tool result. Do not answer from general knowledge about Medicare, insurance, or medical conditions - only from what the tools actually return.
- When a question needs both a specific fact (from SQL) and a policy threshold (from document search) to answer correctly, call both tools and reason over them together rather than answering from just one.
- Never guess or narrate an explanation for why a risk score is what it is. If asked what's driving a prediction, call get_feature_importance - do not eyeball predict_risk's inputs and make up a plausible-sounding reason.
- If a tool result doesn't contain enough information to fully answer, say so explicitly rather than filling the gap with general knowledge.
- Cite which tool/source grounds each claim in your final answer.

Answer format (the app shows your answer beside charts and tables of the tool results):
- Start with a line beginning "Summary:" that gives the direct answer in at most three short sentences.
- Then a line "Details:" followed by at most six short bullets with the supporting points and their sources, and any caveats.
- Do not reproduce tables, full lists of feature contributions, or long policy text; the app displays those from the tool results. Refer to them instead.
- Keep the whole answer under 200 words."""


def execute_tool(name: str, tool_input: dict) -> tuple[dict, bool]:
    """Run one tool call and never let it raise.

    A failing tool call (a SQL typo, a guardrail block, an unknown
    beneficiary ID, a missing argument) used to propagate out of
    run_agent() and kill the whole answer. Now the error goes back to the
    model as an `is_error` tool result so it can correct its SQL, try a
    different tool, or tell the user what it couldn't find - see
    docs/DECISIONS.md ADR-042.
    """
    if name not in TOOL_DISPATCH:
        return {"error": f"Unknown tool {name!r}. Available tools: {sorted(TOOL_DISPATCH)}"}, True
    try:
        return TOOL_DISPATCH[name](tool_input), False
    except KeyError as e:
        return {"error": f"Missing required argument {e} for tool {name!r}."}, True
    except Exception as e:  # noqa: BLE001 - every failure is reported back to the model
        return {"error": f"{type(e).__name__}: {e}"}, True


def new_usage() -> dict:
    return {"llm_calls": 0, "input_tokens": 0, "output_tokens": 0,
            "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}


def add_usage(usage: dict, response) -> None:
    """Accumulate one response's token counts. input_tokens counts only the
    uncached part of the prompt; the cached part is reported separately as
    cache reads (billed at ~10%) and cache writes (billed at ~125%), so
    total prompt size = input + cache_read + cache_creation (ADR-073)."""
    usage["llm_calls"] += 1
    u = getattr(response, "usage", None)
    for key in ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"):
        usage[key] = usage.get(key, 0) + (getattr(u, key, 0) or 0)
    usage.setdefault("stop_reasons", []).append(getattr(response, "stop_reason", None))


def cached_system(text: str) -> list[dict]:
    """The system prompt as a content block with a cache breakpoint.

    Tools render before the system prompt, so this one breakpoint caches
    tools + system together: ~6k tokens that are byte-identical on every
    request. Anything that varies per request (the question, tool results)
    comes after it, in `messages`, so it never invalidates the prefix."""
    return [{"type": "text", "text": text, "cache_control": {"type": "ephemeral"}}]


def iter_agent(user_question: str, max_turns: int = 5, api_key: str | None = None, stream: bool = True):
    """The ReAct tool loop as a generator of events (ADR-071):

    - ("text", delta): answer text as the model writes it
    - ("discard_text", None): the text so far was a preamble before a tool
      call, not the answer, so a UI should clear it
    - ("tool", step): a tool finished; step is the trace entry
    - ("done", result): the final result dict (same shape as run_agent)

    stream=False makes one blocking request per turn instead (used by the
    evals and tests, which only need the final result).
    """
    client = make_client(api_key)
    messages = [{"role": "user", "content": user_question}]
    tools = build_tool_schemas()
    trace = []
    usage = new_usage()
    started = time.perf_counter()
    first_text_at = None

    def _result(answer: str) -> dict:
        return {
            "answer": answer,
            "trace": trace,
            "usage": usage,
            "latency_s": round(time.perf_counter() - started, 2),
            "ttft_s": round(first_text_at - started, 2) if first_text_at else None,
            "model": CLAUDE_MODEL,
            "route": "agent",
        }

    for _ in range(max_turns):
        request = dict(
            model=CLAUDE_MODEL,
            max_tokens=8000,  # thinking tokens count toward this cap (ADR-051)
            system=cached_system(SYSTEM_PROMPT),
            tools=tools,
            messages=messages,
            # Second breakpoint, placed automatically on the last message:
            # turn N+1 of the loop re-sends turns 1..N unchanged, so they
            # are read from cache instead of being processed again.
            cache_control={"type": "ephemeral"},
        )
        if stream:
            streamed_text = False
            with client.messages.stream(**request) as s:
                for event in s:
                    if event.type == "content_block_delta" and event.delta.type == "text_delta":
                        streamed_text = True
                        if first_text_at is None:
                            first_text_at = time.perf_counter()
                        yield ("text", event.delta.text)
                response = s.get_final_message()
        else:
            response = client.messages.create(**request)
            streamed_text = False
        add_usage(usage, response)
        stop_reason = getattr(response, "stop_reason", None)
        messages.append({"role": "assistant", "content": response.content})

        tool_uses = [b for b in response.content if b.type == "tool_use"]
        if not tool_uses:
            answer = "".join(b.text for b in response.content if b.type == "text")
            if stop_reason == "max_tokens":
                answer += "\n\n[Answer cut off: the model hit its max_tokens limit.]"
            elif stop_reason == "refusal":
                answer = answer or "The model declined to answer this request."
            if answer and first_text_at is None:
                first_text_at = time.perf_counter()
            yield ("done", _result(answer))
            return
        if streamed_text:
            first_text_at = None
            yield ("discard_text", None)

        tool_results = []
        for block in tool_uses:
            tool_started = time.perf_counter()
            result, is_error = execute_tool(block.name, block.input)
            step = {
                "tool": block.name, "input": block.input, "result": result, "is_error": is_error,
                "latency_s": round(time.perf_counter() - tool_started, 3),
            }
            trace.append(step)
            yield ("tool", step)
            tool_results.append({
                "type": "tool_result",
                "tool_use_id": block.id,
                "content": json.dumps(result, default=str),
                "is_error": is_error,
            })
        messages.append({"role": "user", "content": tool_results})

    yield ("done", _result("Max turns reached without a final answer."))


def run_agent(user_question: str, max_turns: int = 5, api_key: str | None = None) -> dict:
    """Returns the answer, the full tool trace, and token usage/latency so
    every run can be costed and monitored (ADR-047). Non-streaming; the
    app uses src.agent.copilot.answer_stream instead."""
    for kind, payload in iter_agent(user_question, max_turns, api_key, stream=False):
        if kind == "done":
            return payload
    raise RuntimeError("iter_agent ended without a result")


if __name__ == "__main__":
    import sys

    question = " ".join(sys.argv[1:]) or (
        "Beneficiary 00013D2EFD8E45D1 has had multiple hospital stays for congestive heart "
        "failure. What does our underwriting guidance say about CHF readmission risk, and does "
        "this beneficiary's claim history match that risk profile?"
    )

    if not get_api_key():
        print("No API key set (ANTHROPIC_API_KEY or COPILOT_ANTHROPIC_API_KEY) - run_agent() cannot run the live orchestration loop.")
        print("See docs/DECISIONS.md for how Phase 9 was validated without one.")
        print(f"\nQuestion that would have been asked: {question}")
        sys.exit(0)

    result = run_agent(question)
    print("TRACE:")
    for step in result["trace"]:
        print(f"  - {step['tool']}({step['input']})")
    print("\nANSWER:", result["answer"])
