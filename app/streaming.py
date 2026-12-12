"""Stream the agent's answer into the page as it is written (ADR-071).

Kept out of streamlit_app.py on purpose: the page layout changes often
(ADR-060/061), while this is plumbing. The page calls stream_answer() where
it used to call run_agent() behind a spinner.
"""

from __future__ import annotations

import streamlit as st

from app.components import escape_markdown_dollars


@st.cache_resource(show_spinner="Loading models...")
def warm_up() -> bool:
    """Pay cold-start costs (risk table, embedding model, SDK import) once
    per server process instead of on the first visitor's question (ADR-070)."""
    from src.agent.copilot import warm_up as _warm_up

    try:
        _warm_up()
    except Exception:  # noqa: BLE001 - a failed warm-up only costs latency later
        pass
    return True


def stream_answer(question: str, api_key: str | None) -> dict:
    """Run the question through src.agent.copilot, showing progress and the
    answer text live, and return the finished result for the full render.

    Before this, the page showed a spinner for the whole 15-20 s run and
    then the answer all at once. Now the first words appear after ~1 s and
    the user reads while the rest is generated."""
    from src.agent.copilot import answer_stream

    warm_up()
    status = st.status("Routing the question...", expanded=False)
    live = st.empty()
    text, result = "", None
    for kind, payload in answer_stream(question, api_key=api_key):
        if kind == "route":
            how = "answer cache" if payload["decided_by"] == "answer_cache" else payload["decided_by"]
            status.update(label=f"Route: {payload['route']} (decided by {how})")
        elif kind == "tool":
            status.write(f"`{payload['tool']}` finished in {payload['latency_s'] * 1000:.0f} ms")
        elif kind == "text":
            text += payload
            live.markdown(escape_markdown_dollars(text))
        elif kind == "discard_text":  # a preamble before a tool call, not the answer
            text = ""
            live.empty()
        elif kind == "done":
            result = payload
    live.empty()
    if result is not None:
        label = f"Done in {result['latency_s']:.1f}s via {result.get('route', 'agent')}"
        if result.get("cache_hit"):
            label += " (served from answer cache)"
        elif result.get("ttft_s") is not None:
            label += f", first words after {result['ttft_s']:.1f}s"
        status.update(label=label, state="complete")
    return result
