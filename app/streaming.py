"""Stream the agent's answer into the page as it is written (ADR-071).

Kept out of streamlit_app.py on purpose: the page layout changes often
(ADR-060/061), while this is plumbing. The page calls stream_answer() where
it used to call run_agent() behind a spinner.
"""

from __future__ import annotations

import streamlit as st

from app.components import escape_markdown_dollars, split_answer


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


def stream_answer(question: str, api_key: str | None, panel_height: int | None = None) -> dict:
    """Run the question through src.agent.copilot, showing progress and the
    answer text live, and return the finished result for the full render.

    Before this, the page showed a spinner for the whole 15-20 s run and
    then the answer all at once. Now the first words appear after ~1 s and
    the user reads while the rest is generated.

    With panel_height, the live view takes the dashboard's shape (ADR-061):
    the answer streams into a fixed-height panel where the answer panel
    will sit, and tool progress fills the space the charts will take, so
    the page doesn't jump or grow past one screen while it runs."""
    from src.agent.copilot import answer_stream

    warm_up()
    if panel_height:
        c_text, c_status = st.columns([4, 8])
        live_box = c_text.container(height=panel_height, border=True)
        live_box.markdown("**Answer**")
        live = live_box.empty()
        status = c_status.status("Routing the question...", expanded=True)
    else:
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
            if panel_height:  # same Summary / Details styling as the finished panel
                summary, details = split_answer(text)
                with live.container():
                    st.markdown(escape_markdown_dollars(summary))
                    if details:
                        st.caption(escape_markdown_dollars(details))
            else:
                live.markdown(escape_markdown_dollars(text))
        elif kind == "discard_text":  # a preamble before a tool call, not the answer
            text = ""
            live.empty()
        elif kind == "done":
            result = payload
    if not panel_height:
        live.empty()
    if result is not None:
        status.update(label=run_label(result), state="complete")
    return result


def run_label(result: dict) -> str:
    label = f"Done in {result['latency_s']:.1f}s via {result.get('route', 'agent')}"
    if result.get("cache_hit"):
        label += " (served from answer cache)"
    elif result.get("ttft_s") is not None:
        label += f", first words after {result['ttft_s']:.1f}s"
    return label
