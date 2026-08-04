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

import os

from src.agent.tools import TOOL_DISPATCH, build_tool_schemas

SYSTEM_PROMPT = """You are an assistant for insurance underwriting and claims questions over a Medicare claims dataset (CMS DE-SynPUF, synthetic data).

You have four tools: a SQL tool for specific beneficiary/claim data and aggregate statistics, a document search tool for underwriting policy/guideline questions, a risk prediction tool for a beneficiary's high-cost probability, and a feature importance tool for what's actually driving a given risk score. You may call any of them, in any combination or sequence, before answering.

Hard rules:
- Ground every factual claim in a tool result. Do not answer from general knowledge about Medicare, insurance, or medical conditions - only from what the tools actually return.
- When a question needs both a specific fact (from SQL) and a policy threshold (from document search) to answer correctly, call both tools and reason over them together rather than answering from just one.
- Never guess or narrate an explanation for why a risk score is what it is. If asked what's driving a prediction, call get_feature_importance - do not eyeball predict_risk's inputs and make up a plausible-sounding reason.
- If a tool result doesn't contain enough information to fully answer, say so explicitly rather than filling the gap with general knowledge.
- Cite which tool/source grounds each claim in your final answer."""


def run_agent(user_question: str, max_turns: int = 5) -> dict:
    import anthropic

    client = anthropic.Anthropic()
    messages = [{"role": "user", "content": user_question}]
    trace = []

    for _ in range(max_turns):
        response = client.messages.create(
            model="claude-sonnet-4-5",
            max_tokens=1024,
            system=SYSTEM_PROMPT,
            tools=build_tool_schemas(),
            messages=messages,
        )
        messages.append({"role": "assistant", "content": response.content})

        tool_uses = [b for b in response.content if b.type == "tool_use"]
        if not tool_uses:
            final_text = "".join(b.text for b in response.content if b.type == "text")
            return {"answer": final_text, "trace": trace}

        tool_results = []
        for block in tool_uses:
            result = TOOL_DISPATCH[block.name](block.input)
            trace.append({"tool": block.name, "input": block.input, "result": result})
            tool_results.append({
                "type": "tool_result",
                "tool_use_id": block.id,
                "content": str(result),
            })
        messages.append({"role": "user", "content": tool_results})

    return {"answer": "Max turns reached without a final answer.", "trace": trace}


if __name__ == "__main__":
    import sys

    question = " ".join(sys.argv[1:]) or (
        "Beneficiary 00013D2EFD8E45D1 has had multiple hospital stays for congestive heart "
        "failure. What does our underwriting guidance say about CHF readmission risk, and does "
        "this beneficiary's claim history match that risk profile?"
    )

    if not os.environ.get("ANTHROPIC_API_KEY"):
        print("No ANTHROPIC_API_KEY set - run_agent() cannot run the live orchestration loop.")
        print("See docs/DECISIONS.md for how Phase 9 was validated without one.")
        print(f"\nQuestion that would have been asked: {question}")
        sys.exit(0)

    result = run_agent(question)
    print("TRACE:")
    for step in result["trace"]:
        print(f"  - {step['tool']}({step['input']})")
    print("\nANSWER:", result["answer"])
