"""The Streamlit renderers' pure helpers (ADR-060). Rendering itself is
checked by running the app; these pin the parts that can be wrong silently."""

from __future__ import annotations

import pandas as pd
import pytest

from app import components


def test_dollar_signs_are_escaped_so_markdown_does_not_render_math():
    text = "Total cost is $152,720: inpatient $136,000 and Rx $12,390."
    escaped = components.escape_markdown_dollars(text)
    assert escaped.count("\\$") == 3
    assert components.escape_markdown_dollars(escaped) == escaped  # idempotent


def test_flattened_guideline_table_is_rebuilt():
    text = (
        "Intro.\n"
        "Tier: Low; Criteria: below the 75th percentile; Recommended Action: No intervention.\n"
        "Tier: High; Criteria: at or above the 90th; Recommended Action: Case management referral; review gaps.\n"
        "Closing prose."
    )
    parts = components.split_flattened_tables(text)
    assert parts[0] == "Intro."
    table = parts[1]
    assert isinstance(table, pd.DataFrame)
    assert list(table.columns) == ["Tier", "Criteria", "Recommended Action"]
    assert table["Recommended Action"].iloc[1] == "Case management referral; review gaps"
    assert parts[2] == "Closing prose."


def test_single_key_value_sentence_stays_prose():
    text = "Note: this is not a table; Reason: one line only."
    assert components.split_flattened_tables(text) == [text]


def test_waterfall_runs_from_base_value_to_model_output():
    importance = {
        "base_value_log_odds": -0.5,
        "model_output_log_odds": 0.3,
        "other_features_contribution": 0.2,
        "top_contributors": [
            {"feature": "ip_claims_08_09", "value": 9.0, "shap_contribution": -0.4},
            {"feature": "op_cost_08_09", "value": 4130.0, "shap_contribution": 0.6},
            {"feature": "sp_diabetes", "value": True, "shap_contribution": 0.4},
        ],
    }
    df = components.shap_waterfall_frame(importance)
    assert df["start"].iloc[0] == pytest.approx(-0.5)
    assert df["end"].iloc[-1] == pytest.approx(0.3)
    assert (df["start"].iloc[1:].values == pytest.approx(df["end"].iloc[:-1].values))
    assert df["label"].tolist() == [
        "Inpatient claims (prior) = 9", "Outpatient cost (prior) = $4,130",
        "Diabetes = yes", "All other features",
    ]
    assert df["direction"].tolist() == ["Lowers risk", "Raises risk", "Raises risk", "Raises risk"]


def test_cost_history_rejects_bad_ids():
    from src.model.predict import InvalidBeneficiaryIdError

    with pytest.raises(InvalidBeneficiaryIdError):
        components.cost_history("x' OR 1=1 --")


@pytest.mark.parametrize("answer, summary, details", [
    ("Summary: Short answer.\nDetails:\n- **Score** (predict_risk): x\n- b",
     "Short answer.", "- **Score** (predict_risk): x\n- b"),
    ("**Summary:** A.\n\n**Details:**\n- one", "A.", "- one"),
    ("No format at all.\n\nSecond para.", "No format at all.", "Second para."),
    ("Just one line.", "Just one line.", ""),
])
def test_split_answer(answer, summary, details):
    """The dashboard shows the summary large and the details small (ADR-061);
    markdown bold around the labels must not leak into either part."""
    assert components.split_answer(answer) == (summary, details)


def test_card_body_drops_headings_the_card_header_already_shows():
    title, section = "CHF Readmission Risk", "Risk Criteria"
    assert components._strip_leading_heading(
        "CHF Readmission Risk - Risk Criteria\n\nBody.", title, section) == "Body."
    assert components._strip_leading_heading("# CHF Readmission Risk\n\n## Risk Criteria\nBody.", title, section) == "Body."
    assert components._strip_leading_heading("# Other heading\nBody.", title, section) == "# Other heading\nBody."
