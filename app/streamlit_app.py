"""Phase 13: Streamlit demo interface.

Two sections, deliberately: most of this pipeline (SQL, retrieval, risk
model) doesn't need an LLM at all - only the agent's final orchestration
and answer synthesis do. So "Explore the Tools Directly" works for any
visitor with no API key, and "Ask the Agent" is gated on one being
provided in the sidebar (never stored - set on the session's environment
only, for the lifetime of that browser session).
"""

from __future__ import annotations

import sys
from pathlib import Path

# Streamlit can be launched with a working directory that doesn't put the
# project root on sys.path (e.g. run from a parent directory) - insert it
# explicitly rather than assume `streamlit run` was invoked from the repo root.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import streamlit as st

from src.config import get_api_key
from src.agent.tools import (
    get_feature_importance,
    lookup_code,
    predict_risk,
    query_claims_db,
    search_claim_notes,
    search_reference_docs,
)

st.set_page_config(page_title="Insurance Claims Copilot", layout="wide")

with st.sidebar:
    st.markdown("### Anthropic API Key")
    api_key = st.text_input(
        "Only needed for the full agent demo below — never stored, "
        "set for this browser session only.",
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
        "What does our underwriting guidance say about CHF readmission risk?",
        "Beneficiary 35F495900193DFA9 has had multiple hospital stays for CHF. "
        "What does our underwriting guidance say about CHF readmission risk, and "
        "does this beneficiary's claim history match that risk profile?",
        "What's the risk score for beneficiary 35F495900193DFA9, what's driving "
        "it, and what does underwriting policy say we should do about that tier?",
    ]
    question = st.selectbox("Example questions", ["(write your own)"] + example_questions)
    if question == "(write your own)":
        question = st.text_input("Your question")

    if st.button("Ask", disabled=not question):
        if not api_key:
            st.error("Add an Anthropic API key in the sidebar to run the live agent.")
        else:
            from src.agent.agent import run_agent

            with st.spinner("Running agent..."):
                result = run_agent(question, api_key=api_key)
            st.markdown("### Answer")
            st.write(result["answer"])
            usage = result["usage"]
            st.caption(
                f"{result['model']} · {usage['llm_calls']} LLM calls · "
                f"{usage['input_tokens']:,} input / {usage['output_tokens']:,} output tokens · "
                f"{result['latency_s']}s"
            )
            st.markdown("### Tool trace")
            for step in result["trace"]:
                label = f"{step['tool']}({step['input']})"
                if step.get("is_error"):
                    label = "Tool error: " + label
                with st.expander(label):
                    st.json(step["result"])

with tab_tools:
    st.markdown("No API key needed — these call the real pipeline directly.")

    col1, col2 = st.columns(2)

    with col1:
        st.markdown("#### Guideline retrieval (Phase 8)")
        rag_query = st.text_input(
            "Question", value="When should a CHF patient be flagged for case management?",
            key="rag_query",
        )
        if st.button("Retrieve"):
            result = search_reference_docs(rag_query)
            if "answer" in result and result.get("generation_method") == "no_match_threshold_short_circuit":
                st.warning(result["answer"])
            for c in result["chunks"]:
                with st.expander(f"{c['id']} (distance={c['distance']:.3f})"):
                    st.text(c["text"])

    with col2:
        st.markdown("#### SQL tool (Phase 6, read-only)")
        sql = st.text_area(
            "SQL query", value="SELECT COUNT(DISTINCT DESYNPUF_ID) AS n FROM beneficiary WHERE SP_CHF = true",
            key="sql_query",
        )
        if st.button("Run query"):
            try:
                result = query_claims_db(sql)
                st.dataframe(
                    {col: [row[i] for row in result["rows"]] for i, col in enumerate(result["columns"])}
                )
                if result["truncated"]:
                    st.caption(f"Truncated to {len(result['rows'])} rows.")
            except Exception as e:
                st.error(f"{type(e).__name__}: {e}")

    st.markdown("---")
    st.markdown("#### Risk model (Phase 10)")
    bene_id = st.text_input("Beneficiary DESYNPUF_ID", value="35F495900193DFA9", key="bene_id")
    if st.button("Predict risk"):
        try:
            risk = predict_risk(bene_id)
            importance = get_feature_importance(bene_id)
            c1, c2 = st.columns(2)
            c1.metric(
                "High-cost probability (calibrated)",
                f"{risk['high_cost_probability']:.1%}",
                risk["predicted_risk_band"],
                delta_color="off",
            )
            c1.caption(f"Population base rate: {risk['population_base_rate']:.1%}")
            c2.json(importance["top_contributors"])
        except Exception as e:
            st.error(f"{type(e).__name__}: {e}")

    st.markdown("---")
    col3, col4 = st.columns(2)

    with col3:
        st.markdown("#### Medical code lookup")
        code_query = st.text_input("Code or keyword", value="428.0", key="code_query")
        if st.button("Look up"):
            try:
                st.dataframe(lookup_code(code_query)["matches"])
            except Exception as e:
                st.error(f"{type(e).__name__}: {e}")

    with col4:
        st.markdown("#### Claim notes search")
        notes_query = st.text_input("Search notes", value="follow-up care coordination", key="notes_query")
        if st.button("Search notes"):
            try:
                result = search_claim_notes(notes_query)
                st.caption(result.get("disclosure", ""))
                for n in result["notes"]:
                    with st.expander(f"{n['claim_type']} claim {n['claim_id']} · {n['desynpuf_id']} (distance={n['distance']})"):
                        st.write(n["note_text"])
            except Exception as e:
                st.error(f"{type(e).__name__}: {e}")
