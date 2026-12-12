"""Phase 13: Streamlit demo interface.

Two sections, deliberately: most of this pipeline (SQL, retrieval, risk
model) doesn't need an LLM at all - only the agent's final orchestration
and answer synthesis do. So "Explore the Tools" works for any visitor with
no API key, and "Ask the Agent" needs one (entered under the key button,
never stored - kept in this browser session's widget state only).

Tool outputs are drawn as charts by app/components.py (ADR-060), laid out
as a one-screen dashboard with secondary details in hover tooltips and
popovers (ADR-061).
"""

from __future__ import annotations

import sys
from pathlib import Path

# Streamlit can be launched with a working directory that doesn't put the
# project root on sys.path (e.g. run from a parent directory) - insert it
# explicitly rather than assume `streamlit run` was invoked from the repo root.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import streamlit as st

from app.components import (
    DASHBOARD_PANEL_HEIGHT,
    inject_dashboard_css,
    render_agent_dashboard,
    render_codes,
    render_notes,
    render_reference_docs,
    render_risk_profile,
    render_sql,
)
from src.agent.tools import (
    get_feature_importance,
    lookup_code,
    predict_risk,
    query_claims_db,
    search_claim_notes,
    search_reference_docs,
)
from src.config import get_api_key
from src.model.predict import band_cutoffs

st.set_page_config(page_title="Insurance Claims Copilot", page_icon="🩺", layout="wide",
                   initial_sidebar_state="collapsed")
inject_dashboard_css()


@st.cache_data(show_spinner=False)
def _cutoffs() -> dict | None:
    try:
        return band_cutoffs()
    except Exception:  # noqa: BLE001 - the gauge still works without band shading
        return None


EXAMPLE_QUESTIONS = [
    "What's the risk score for beneficiary 35F495900193DFA9, what's driving "
    "it, and what does underwriting policy say we should do about that tier?",
    "Beneficiary 35F495900193DFA9 has had multiple hospital stays for CHF. "
    "What does our underwriting guidance say about CHF readmission risk, and "
    "does this beneficiary's claim history match that risk profile?",
    "What does our underwriting guidance say about CHF readmission risk?",
    "How many beneficiaries had CHF in each year?",
]

# Header: title, plus the API key and project info behind two small
# popovers instead of a sidebar, which would cost ~300px of width.
h_title, h_key, h_about = st.columns([8, 1.2, 1.2], vertical_alignment="bottom")
h_title.title("Insurance Claims Copilot")
with h_key.popover("API key", icon=":material/key:", width="stretch"):
    typed_key = st.text_input(
        "Anthropic API key", type="password",
        help="Only needed for Ask the Agent. Never stored: kept in this browser session only.",
    )
    # The key is passed straight to this request's Anthropic client. It is NOT
    # written to os.environ: that is process-wide, so on a shared server one
    # visitor's key would be used for every other visitor (ADR-046).
api_key = typed_key or get_api_key()
with h_about.popover("About", icon=":material/info:", width="stretch"):
    st.markdown(
        "A retrieval-augmented, tool-using LLM assistant over CMS's synthetic "
        "Medicare claims data (DE-SynPUF). **All data is synthetic**, no real "
        "beneficiary information.\n\n"
        "The [repo](https://github.com/kevinlimk/insurance-claims-copilot) documents "
        "every design decision and why it was made (docs/DECISIONS.md)."
    )

tab_agent, tab_tools = st.tabs(["Ask the Agent", "Explore the Tools (no key needed)"])

with tab_agent:
    q_col, ask_col = st.columns([10, 1], vertical_alignment="bottom")
    question = q_col.selectbox(
        "Ask a question about a beneficiary, claims or underwriting policy",
        EXAMPLE_QUESTIONS, index=0, accept_new_options=True,
        help="Pick an example or type your own. The agent chooses among six tools: SQL, guideline "
             "search, risk prediction, SHAP explanation, medical code lookup and claim-note search.",
    )
    if ask_col.button("Ask", type="primary", width="stretch", disabled=not question):
        if not api_key:
            st.error("Add an Anthropic API key (key button, top right) to run the live agent.")
        else:
            from app.streaming import stream_answer

            # Stream into a layout shaped like the dashboard, then rerun so
            # the finished page is the dashboard alone, still one screen.
            st.session_state.pop("agent_result", None)
            result = stream_answer(question, api_key, panel_height=DASHBOARD_PANEL_HEIGHT)
            if result is not None:
                st.session_state["agent_result"] = result
                st.session_state["agent_question"] = question
                st.rerun()

    # Kept in session state so the answer survives reruns (opening a
    # popover, switching tabs) instead of disappearing.
    if "agent_result" in st.session_state:
        if st.session_state.get("agent_question") != question:
            st.caption(f"Showing the answer to: {st.session_state['agent_question']}")
        render_agent_dashboard(st.session_state["agent_result"], _cutoffs())

with tab_tools:
    t_risk, t_docs, t_sql, t_codes = st.tabs(
        ["Beneficiary risk profile", "Guideline search", "SQL (read-only)", "Codes & claim notes"])

    with t_risk:
        c_in, c_btn = st.columns([10, 1], vertical_alignment="bottom")
        bene_id = c_in.text_input("Beneficiary DESYNPUF_ID", value="35F495900193DFA9", key="bene_id",
                                  help="16 hex characters. Calls predict_risk and get_feature_importance directly.")
        if c_btn.button("Predict", type="primary", width="stretch"):
            st.session_state["profile_id"] = bene_id
        if "profile_id" in st.session_state:
            try:
                pid = st.session_state["profile_id"]
                render_risk_profile(predict_risk(pid), get_feature_importance(pid, top_n=8), _cutoffs())
            except Exception as e:
                st.error(f"{type(e).__name__}: {e}")

    with t_docs:
        c_in, c_btn = st.columns([10, 1], vertical_alignment="bottom")
        rag_query = c_in.text_input(
            "Question", value="When should a CHF patient be flagged for case management?", key="rag_query")
        if c_btn.button("Search", type="primary", width="stretch"):
            st.session_state["rag_result"] = search_reference_docs(rag_query)
        if "rag_result" in st.session_state:
            with st.container(height=640, border=False):
                render_reference_docs(st.session_state["rag_result"])

    with t_sql:
        c_in, c_btn = st.columns([10, 1], vertical_alignment="bottom")
        sql = c_in.text_area(
            "SQL query", height=68,
            value=(
                "SELECT year, COUNT(DISTINCT DESYNPUF_ID) AS beneficiaries_with_chf\n"
                "FROM beneficiary WHERE SP_CHF = true GROUP BY year ORDER BY year"
            ),
            key="sql_query",
        )
        if c_btn.button("Run", type="primary", width="stretch"):
            try:
                st.session_state["sql_result"] = query_claims_db(sql)
                st.session_state.pop("sql_error", None)
            except Exception as e:
                st.session_state["sql_error"] = f"{type(e).__name__}: {e}"
                st.session_state.pop("sql_result", None)
        if "sql_error" in st.session_state:
            st.error(st.session_state["sql_error"])
        if "sql_result" in st.session_state:
            render_sql(st.session_state["sql_result"])

    with t_codes:
        col3, col4 = st.columns(2, gap="large")
        with col3:
            c_in, c_btn = st.columns([4, 1], vertical_alignment="bottom")
            code_query = c_in.text_input("Medical code or keyword", value="428.0", key="code_query")
            if c_btn.button("Look up", width="stretch"):
                try:
                    st.session_state["code_result"] = lookup_code(code_query)
                except Exception as e:
                    st.session_state.pop("code_result", None)
                    st.error(f"{type(e).__name__}: {e}")
            if "code_result" in st.session_state:
                render_codes(st.session_state["code_result"])
        with col4:
            c_in, c_btn = st.columns([4, 1], vertical_alignment="bottom")
            notes_query = c_in.text_input("Search claim notes", value="follow-up care coordination",
                                          key="notes_query")
            if c_btn.button("Search", key="notes_btn", width="stretch"):
                try:
                    st.session_state["notes_result"] = search_claim_notes(notes_query)
                except Exception as e:
                    st.session_state.pop("notes_result", None)
                    st.error(f"{type(e).__name__}: {e}")
            if "notes_result" in st.session_state:
                with st.container(height=600, border=False):
                    render_notes(st.session_state["notes_result"])
