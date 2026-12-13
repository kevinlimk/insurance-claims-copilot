"""ADR-040 (injection), ADR-041 (calibration) and ADR-033 (no leakage)."""

from __future__ import annotations

import duckdb
import numpy as np
import pytest

from src.config import DB_PATH
from src.model import predict
from src.model.features import FEATURE_COLUMNS, build_features
from tests.fixture_data import KNOWN_ID


def test_predict_risk_shape():
    result = predict.predict_risk(KNOWN_ID)
    assert 0.0 <= result["high_cost_probability"] <= 1.0
    assert result["predicted_risk_band"] in {
        "Top 10% predicted risk", "Top 10-25% predicted risk", "Below top 25% predicted risk",
    }
    assert "NOT the underwriting guideline's cost tier" in result["note"]


def test_ids_are_normalized():
    assert predict.predict_risk(KNOWN_ID.lower())["desynpuf_id"] == KNOWN_ID


@pytest.mark.parametrize("bad_id", [
    "x'); COPY (SELECT * FROM beneficiary) TO '/tmp/exfil.csv'; SELECT ('",
    "' OR 1=1 --",
    "00013D2EFD8E45D",     # 15 chars
    "00013D2EFD8E45D1Z",   # 17 chars
    "",
])
def test_injection_and_malformed_ids_rejected(bad_id, tmp_path):
    with pytest.raises(predict.InvalidBeneficiaryIdError):
        predict.predict_risk(bad_id)
    with pytest.raises(predict.InvalidBeneficiaryIdError):
        predict.get_feature_importance(bad_id)


def test_build_features_binds_ids_as_parameters(tmp_path):
    """Even with validation bypassed, the feature query must treat the ID
    as data: the exploit string is just an ID that matches nobody."""
    target = tmp_path / "exfil.csv"
    exploit = f"x'); COPY (SELECT * FROM beneficiary) TO '{target}'; SELECT ('"
    con = duckdb.connect(str(DB_PATH), read_only=True)
    try:
        df = build_features(con, desynpuf_ids=[exploit])
    finally:
        con.close()
    assert len(df) == 0
    assert not target.exists()


def test_unknown_beneficiary():
    with pytest.raises(predict.BeneficiaryNotFoundError):
        predict.predict_risk("FFFFFFFFFFFFFFFF")


def test_feature_importance_units_are_labelled():
    result = predict.get_feature_importance(KNOWN_ID)
    assert "base_value_log_odds" in result
    assert "log-odds" in result["units"]
    assert len(result["top_contributors"]) == 5


def test_feature_importance_adds_up_to_model_output():
    """Base value + top contributors + the rest = the raw model score, so a
    waterfall chart built from the tool output is exact (ADR-060)."""
    result = predict.get_feature_importance(KNOWN_ID)
    total = (
        result["base_value_log_odds"]
        + sum(c["shap_contribution"] for c in result["top_contributors"])
        + result["other_features_contribution"]
    )
    assert total == pytest.approx(result["model_output_log_odds"], abs=1e-3)
    raw = predict._load_model().predict(
        predict._get_features(KNOWN_ID)[predict.FEATURE_COLUMNS], output_margin=True
    )[0]
    assert result["model_output_log_odds"] == pytest.approx(float(raw), abs=1e-3)


def test_band_cutoffs():
    cutoffs = predict.band_cutoffs()
    assert 0 < cutoffs["base_rate"] < 1
    assert cutoffs["top_25_pct"] <= cutoffs["top_10_pct"]


def test_calibrate_and_band_helpers():
    calibration = {
        "isotonic_x": [0.0, 0.5, 1.0], "isotonic_y": [0.0, 0.1, 0.4],
        "band_cutoffs": {"top_10_pct": 0.2, "top_25_pct": 0.1},
    }
    assert np.allclose(predict.calibrate(np.array([0.25, 0.75]), calibration), [0.05, 0.25])
    assert predict.risk_band(0.3, calibration) == "Top 10% predicted risk"
    assert predict.risk_band(0.15, calibration) == "Top 10-25% predicted risk"
    assert predict.risk_band(0.05, calibration) == "Below top 25% predicted risk"


def test_calibrated_mean_matches_base_rate():
    """The whole point of ADR-041: average predicted probability should be
    close to the real rate, not 4x it."""
    con = duckdb.connect(str(DB_PATH), read_only=True)
    try:
        X = build_features(con)
    finally:
        con.close()
    calibration = predict._load_calibration()
    raw = predict._load_model().predict_proba(X[FEATURE_COLUMNS])[:, 1]
    calibrated = predict.calibrate(raw, calibration)
    assert abs(calibrated.mean() - calibration["base_rate"]) < 0.05


def test_features_ignore_2010_claims():
    """Leakage guard (ADR-033): adding a huge 2010 claim must not change
    any feature, because 2010 is the outcome year."""
    con = duckdb.connect()
    con.execute(f"ATTACH '{DB_PATH}' AS src (READ_ONLY)")
    for table in ("beneficiary", "inpatient", "outpatient", "rx"):
        con.execute(f"CREATE TABLE {table} AS SELECT * FROM src.{table}")
    before = build_features(con, desynpuf_ids=[KNOWN_ID])
    con.execute(f"""
        INSERT INTO inpatient (DESYNPUF_ID, CLM_ID, CLM_FROM_DT, CLM_PMT_AMT)
        VALUES ('{KNOWN_ID}', 'LEAK', TIMESTAMP '2010-06-01', 999999)
    """)
    after = build_features(con, desynpuf_ids=[KNOWN_ID])
    assert before.equals(after)
