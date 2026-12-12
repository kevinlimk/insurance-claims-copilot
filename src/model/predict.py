"""Serve the risk model for a single beneficiary: a calibrated probability
(predict_risk) and real computed SHAP feature attribution
(get_feature_importance) - never an LLM narrating a guess at which
features mattered, per docs/DECISIONS.md ADR-012.

Both tools take a beneficiary ID that comes straight from LLM output, so
it is validated against the DE-SynPUF ID format and bound as a query
parameter, on a connection with external access disabled - see
docs/DECISIONS.md ADR-040.
"""

from __future__ import annotations

import json
import re

import duckdb
import numpy as np
import shap
import xgboost as xgb

from src.config import CALIBRATION_PATH, DB_PATH, MODEL_PATH
from src.model.features import FEATURE_COLUMNS, build_features

BACKGROUND_SAMPLE_SIZE = 100
RANDOM_SEED = 42
TOP_N_CONTRIBUTORS = 5

# Every DESYNPUF_ID in Sample 1 is exactly 16 uppercase hex characters
# (checked against all 343,644 beneficiary rows).
DESYNPUF_ID_RE = re.compile(r"^[0-9A-F]{16}$")

_model = None
_explainer = None
_calibration = None


class InvalidBeneficiaryIdError(ValueError):
    pass


class BeneficiaryNotFoundError(ValueError):
    pass


def validate_desynpuf_id(desynpuf_id: str) -> str:
    if not isinstance(desynpuf_id, str):
        raise InvalidBeneficiaryIdError("desynpuf_id must be a string.")
    cleaned = desynpuf_id.strip().upper()
    if not DESYNPUF_ID_RE.match(cleaned):
        raise InvalidBeneficiaryIdError(
            f"{desynpuf_id!r} is not a valid DESYNPUF_ID (expected 16 hexadecimal characters)."
        )
    return cleaned


def _connect() -> duckdb.DuckDBPyConnection:
    return duckdb.connect(str(DB_PATH), read_only=True, config={"enable_external_access": False})


def _load_model() -> xgb.XGBClassifier:
    global _model
    if _model is None:
        _model = xgb.XGBClassifier()
        _model.load_model(str(MODEL_PATH))
    return _model


def _load_calibration() -> dict:
    """Isotonic calibration map and population band cutoffs written by
    train.py. See docs/DECISIONS.md ADR-041 for why the raw XGBoost output
    can't be reported as a probability."""
    global _calibration
    if _calibration is None:
        _calibration = json.loads(CALIBRATION_PATH.read_text())
    return _calibration


def calibrate(raw_scores: np.ndarray, calibration: dict) -> np.ndarray:
    return np.interp(raw_scores, calibration["isotonic_x"], calibration["isotonic_y"])


def band_cutoffs() -> dict:
    """Population base rate and the calibrated-probability cutoffs for the
    top-10% and top-25% risk bands, for displaying a score in context."""
    calibration = _load_calibration()
    return {"base_rate": calibration["base_rate"], **calibration["band_cutoffs"]}


def risk_band(probability: float, calibration: dict) -> str:
    cutoffs = calibration["band_cutoffs"]
    if probability >= cutoffs["top_10_pct"]:
        return "Top 10% predicted risk"
    if probability >= cutoffs["top_25_pct"]:
        return "Top 10-25% predicted risk"
    return "Below top 25% predicted risk"


def _load_explainer() -> shap.TreeExplainer:
    """Uses feature_perturbation="interventional" with a real background
    sample, not SHAP's default tree_path_dependent mode, because the three
    prior-utilization features are strongly correlated. Note this did NOT
    remove the negative ip_cost_08_09 attribution for the high-utilizer
    example - that turned out to be a legitimate Shapley credit split
    between redundant features, not a bug. See docs/DECISIONS.md ADR-035."""
    global _explainer
    if _explainer is None:
        con = _connect()
        try:
            background = build_features(con).sample(
                n=BACKGROUND_SAMPLE_SIZE, random_state=RANDOM_SEED
            )[FEATURE_COLUMNS]
        finally:
            con.close()
        _explainer = shap.TreeExplainer(
            _load_model(), data=background, feature_perturbation="interventional"
        )
    return _explainer


def _get_features(desynpuf_id: str):
    desynpuf_id = validate_desynpuf_id(desynpuf_id)
    con = _connect()
    try:
        df = build_features(con, desynpuf_ids=[desynpuf_id])
    finally:
        con.close()
    if len(df) == 0:
        raise BeneficiaryNotFoundError(
            f"No 2008-2010 feature data for beneficiary {desynpuf_id} "
            "(not present in both the 2009 and 2010 beneficiary files)"
        )
    return df


def _risk_payload(desynpuf_id: str, proba: float, calibration: dict, served_from: str) -> dict:
    return {
        "desynpuf_id": desynpuf_id,
        "high_cost_probability": round(proba, 4),
        "population_base_rate": calibration["base_rate"],
        "predicted_risk_band": risk_band(proba, calibration),
        "served_from": served_from,
        "note": (
            "Calibrated probability that this beneficiary's 2010 cost lands in the top 10% "
            "(>= 90th percentile), predicted from 2008-2009 features only. The band ranks this "
            "prediction against the whole population. It is NOT the underwriting guideline's "
            "cost tier, which is defined on actual trailing-12-month cost."
        ),
    }


def _cached_row(desynpuf_id: str, use_cache: bool) -> dict | None:
    """The precomputed row for this beneficiary, if there is a valid cache
    (ADR-070). Imported lazily so the batch job can import this module."""
    if not use_cache:
        return None
    from src.model import precompute

    return precompute.lookup(desynpuf_id)


def predict_risk(desynpuf_id: str, use_cache: bool = True) -> dict:
    """Read the precomputed score when there is one (~0.01 ms), otherwise
    build features and run the model live (~50 ms warm)."""
    cleaned = validate_desynpuf_id(desynpuf_id)
    calibration = _load_calibration()
    row = _cached_row(cleaned, use_cache)
    if row is not None:
        return _risk_payload(cleaned, float(row["high_cost_probability"]), calibration, "precomputed")
    df = _get_features(cleaned)
    raw = float(_load_model().predict_proba(df[FEATURE_COLUMNS])[0, 1])
    proba = float(calibrate(np.array([raw]), calibration)[0])
    return _risk_payload(df["desynpuf_id"].iloc[0], proba, calibration, "live")


def get_feature_importance(desynpuf_id: str, top_n: int = TOP_N_CONTRIBUTORS, use_cache: bool = True) -> dict:
    """Real SHAP values for this beneficiary's prediction - what actually
    drove the model's output, not an LLM's guess from eyeballing inputs.
    Values are in the model's raw log-odds space (before calibration):
    signs and relative sizes are meaningful, absolute sizes are not
    percentage points. Served from the precomputed table when possible
    (ADR-070); the numbers are identical either way."""
    cleaned = validate_desynpuf_id(desynpuf_id)
    row = _cached_row(cleaned, use_cache)
    if row is not None:
        from src.model import precompute

        names, values, feature_values = precompute.shap_arrays(row)
        base_value = float(row["base_value_log_odds"])
        served_from = "precomputed"
    else:
        df = _get_features(cleaned)
        shap_values = _load_explainer()(df[FEATURE_COLUMNS])
        names, values = list(FEATURE_COLUMNS), shap_values.values[0]
        feature_values = list(df[FEATURE_COLUMNS].iloc[0])
        base_value = float(shap_values.base_values[0])
        cleaned = df["desynpuf_id"].iloc[0]
        served_from = "live"

    contributions = sorted(zip(names, values, feature_values), key=lambda x: -abs(x[1]))
    # SHAP values are additive: base value + every feature's contribution
    # = the model's raw output for this beneficiary. Returning the total and
    # the sum of the features outside the top 5 lets a waterfall chart add
    # up exactly, instead of silently dropping the long tail (ADR-060).
    model_output = base_value + float(np.sum(values))
    other = sum(float(c) for _, c, _ in contributions[top_n:])
    return {
        "desynpuf_id": cleaned,
        "base_value_log_odds": round(base_value, 4),
        "model_output_log_odds": round(model_output, 4),
        "other_features_contribution": round(other, 4),
        "units": "log-odds contribution to the raw (uncalibrated) model score",
        "served_from": served_from,
        "top_contributors": [
            {"feature": name, "value": (bool(val) if name.startswith(("sp_", "sex_")) else float(val)),
             "shap_contribution": round(float(contrib), 4)}
            for name, contrib, val in contributions[:top_n]
        ],
    }
