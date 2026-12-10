"""Phase 13: Streamlit demo interface.

Two sections, deliberately: most of this pipeline (SQL, retrieval, risk
model) doesn't need an LLM at all - only the agent's final orchestration
and answer synthesis do. So "Explore the Tools Directly" works for any
visitor with no API key, and "Ask the Agent" is gated on one being
provided in the sidebar (never stored - kept in this browser session's
widget state only).

Tool outputs are drawn as charts and cards by app/components.py rather
than shown as JSON or left to the LLM's markdown (ADR-060).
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
    render_agent_result,
    render_codes,
    render_cost_history,
    render_notes,
    render_reference_docs,
    render_risk,
    render_shap,
    render_sql,
)
from src.config import get_api_key
from src.agent.tools import (
    get_feature_importance,
    lookup_code,
    predict_risk,
    query_claims_db,
    search_claim_notes,
    search_reference_docs,
)
from src.model.predict import band_cutoffs

st.set_page_config(page_title="Insurance Claims Copilot", page_icon="🩺", layout="wide")


@st.cache_data(show_spinner=False)
def _cutoffs() -> dict | None:
    try:
        return band_cutoffs()
    except Exception:  # noqa: BLE001 - the gauge still works without band shading
        return None


with st.sidebar:
    st.markdown("### Anthropic API Key")
    api_key = st.text_input(
        "Only needed for the full agent demo — never stored, "
        "kept for this browser session only.",
        type="password",
    )
    # The key is passed straight to this request's Anthropic client and kept
    # only in this browser session's widget state. It is NOT written to
    # os.environ: that is process-wide, so on a shared server one visitor's
    # key would be used for every other visitor (ADR-046).
    api_key = api_key or get_api_key()

    st.markdown("---")
    st.markdown(
        "**About this project**\n\n"
        "A retrieval-augmented, tool-using LLM assistant over CMS's synthetic "
        "Medicare claims data (DE-SynPUF). All data is synthetic — no real "
        "beneficiary information. See the "
        "[repo](https://github.com/kevinlimk/insurance-claims-copilot) for full "
        "documentation, including a decision log of every non-obvious design "
        "choice and why it was made."
    )

st.title("Insurance Claims Copilot")
st.caption("Synthetic Medicare claims data — CMS DE-SynPUF, no real beneficiary information.")

tab_agent, tab_tools = st.tabs(["Ask the Agent", "Explore the Tools Directly"])

with tab_agent:
    st.markdown(
        "The agent decides which of six tools to call — SQL lookup, guideline "
        "retrieval, risk prediction, feature-importance explanation, medical code "
        "lookup, or claim-note search — and can combine them. Requires an API key "
        "in the sidebar."
    )
    example_questions = [
        "What's the risk score for beneficiary 35F495900193DFA9, what's driving "
        "it, and what does underwriting policy say we should do about that tier?",
        "Beneficiary 35F495900193DFA9 has had multiple hospital stays for CHF. "
        "What does our underwriting guidance say about CHF readmission risk, and "
        "does this beneficiary's claim history match that risk profile?",
        "What does our underwriting guidance say about CHF readmission risk?",
    ]
    question = st.selectbox("Example questions", ["(write your own)"] + example_questions, index=1)
    if question == "(write your own)":
        question = st.text_input("Your question")

    if st.button("Ask", type="primary", disabled=not question):
        if not api_key:
            st.error("Add an Anthropic API key in the sidebar to run the live agent.")
        else:
            from src.agent.agent import run_agent

            with st.spinner("Running agent..."):
                st.session_state["agent_result"] = run_agent(question, api_key=api_key)
                st.session_state["agent_question"] = question

    # Kept in session state so the answer survives reruns (expanding the
    # trace, switching tabs) instead of disappearing.
    if "agent_result" in st.session_state:
        st.divider()
        st.markdown(f"**Q:** {st.session_state['agent_question']}")
        render_agent_result(st.session_state["agent_result"], _cutoffs())

with tab_tools:
    st.markdown("No API key needed — these call the real pipeline directly.")

    with st.container(border=True):
        st.markdown("#### Beneficiary risk profile")
        st.caption("Risk model (calibrated XGBoost) with its SHAP explanation, and the claims behind it.")
        c_in, c_btn = st.columns([4, 1], vertical_alignment="bottom")
        bene_id = c_in.text_input("Beneficiary DESYNPUF_ID", value="35F495900193DFA9", key="bene_id")
        if c_btn.button("Predict risk", type="primary", width="stretch"):
            st.session_state["profile_id"] = bene_id
        if "profile_id" in st.session_state:
            try:
                pid = st.session_state["profile_id"]
                risk = predict_risk(pid)
                importance = get_feature_importance(pid, top_n=8)
                left, right = st.columns(2, gap="large")
                with left:
                    st.markdown("**Risk score**")
                    render_risk(risk, _cutoffs())
                    st.markdown("**Claims cost history**")
                    render_cost_history(pid)
                with right:
                    st.markdown("**What's driving the score (SHAP)**")
                    render_shap(importance)
            except Exception as e:
                st.error(f"{type(e).__name__}: {e}")

    col1, col2 = st.columns(2, gap="large")

    with col1, st.container(border=True):
        st.markdown("#### Guideline retrieval")
        rag_query = st.text_input(
            "Question", value="When should a CHF patient be flagged for case management?",
            key="rag_query",
        )
        if st.button("Retrieve"):
            st.session_state["rag_result"] = search_reference_docs(rag_query)
        if "rag_result" in st.session_state:
            render_reference_docs(st.session_state["rag_result"])

    with col2, st.container(border=True):
        st.markdown("#### SQL (read-only)")
        sql = st.text_area(
            "SQL query",
            value=(
                "SELECT year, COUNT(DISTINCT DESYNPUF_ID) AS beneficiaries_with_chf\n"
                "FROM beneficiary WHERE SP_CHF = true GROUP BY year ORDER BY year"
            ),
            key="sql_query",
        )
        if st.button("Run query"):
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

    col3, col4 = st.columns(2, gap="large")

    with col3, st.container(border=True):
        st.markdown("#### Medical code lookup")
        code_query = st.text_input("Code or keyword", value="428.0", key="code_query")
        if st.button("Look up"):
            try:
                st.session_state["code_result"] = lookup_code(code_query)
            except Exception as e:
                st.session_state.pop("code_result", None)
                st.error(f"{type(e).__name__}: {e}")
        if "code_result" in st.session_state:
            render_codes(st.session_state["code_result"])

    with col4, st.container(border=True):
        st.markdown("#### Claim notes search")
        notes_query = st.text_input("Search notes", value="follow-up care coordination", key="notes_query")
        if st.button("Search notes"):
            try:
                st.session_state["notes_result"] = search_claim_notes(notes_query)
            except Exception as e:
                st.session_state.pop("notes_result", None)
                st.error(f"{type(e).__name__}: {e}")
        if "notes_result" in st.session_state:
            render_notes(st.session_state["notes_result"])
