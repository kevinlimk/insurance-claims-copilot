"""Serve the risk model for a single beneficiary: a probability
(predict_risk) and real computed SHAP feature attribution
(get_feature_importance) - never an LLM narrating a guess at which
features mattered, per docs/DECISIONS.md ADR-012.
"""

from __future__ import annotations

from pathlib import Path

import duckdb
import shap
import xgboost as xgb

from src.model.features import FEATURE_COLUMNS, build_features

DB_PATH = Path(__file__).resolve().parents[2] / "data" / "processed" / "insurance_claims.duckdb"
MODEL_PATH = Path(__file__).resolve().parents[2] / "data" / "processed" / "risk_model.json"
BACKGROUND_SAMPLE_SIZE = 100
RANDOM_SEED = 42

_model = None
_explainer = None


def _load_model() -> xgb.XGBClassifier:
    global _model
    if _model is None:
        _model = xgb.XGBClassifier()
        _model.load_model(str(MODEL_PATH))
    return _model


def _load_explainer() -> shap.TreeExplainer:
    """Uses feature_perturbation="interventional" with a real background
    sample, not SHAP's default tree_path_dependent mode. Verified directly
    that the default mode gives misleading attributions here: for one
    beneficiary, it reported a NEGATIVE contribution for ip_cost_08_09,
    but zeroing that exact feature (holding everything else fixed) actually
    DECREASED the prediction - i.e. the true marginal effect was positive.
    tree_path_dependent is known to misattribute credit between correlated
    features (ip_cost_08_09 correlates with ip/op claim counts here);
    interventional mode uses real marginal interventions against an
    explicit background instead. See docs/DECISIONS.md."""
    global _explainer
    if _explainer is None:
        con = duckdb.connect(str(DB_PATH), read_only=True)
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
    con = duckdb.connect(str(DB_PATH), read_only=True)
    try:
        df = build_features(con, desynpuf_ids=[desynpuf_id])
    finally:
        con.close()
    if len(df) == 0:
        raise ValueError(
            f"No 2008-2010 feature data for beneficiary {desynpuf_id} "
            "(not present in both the 2009 and 2010 beneficiary files)"
        )
    return df


def predict_risk(desynpuf_id: str) -> dict:
    df = _get_features(desynpuf_id)
    model = _load_model()
    proba = float(model.predict_proba(df[FEATURE_COLUMNS])[0, 1])
    tier = "High" if proba >= 0.5 else ("Medium" if proba >= 0.25 else "Low")
    return {
        "desynpuf_id": desynpuf_id,
        "high_cost_probability": round(proba, 4),
        "tier": tier,
        "note": "Probability of 2010 cost landing in the top 10% (>= 90th percentile), "
                "predicted from 2008-2009 features only.",
    }


def get_feature_importance(desynpuf_id: str) -> dict:
    """Real SHAP values for this beneficiary's prediction - what actually
    drove the model's output, not an LLM's guess from eyeballing inputs."""
    df = _get_features(desynpuf_id)
    explainer = _load_explainer()
    shap_values = explainer(df[FEATURE_COLUMNS])

    contributions = sorted(
        zip(FEATURE_COLUMNS, shap_values.values[0], df[FEATURE_COLUMNS].iloc[0]),
        key=lambda x: -abs(x[1]),
    )
    return {
        "desynpuf_id": desynpuf_id,
        "base_rate": round(float(shap_values.base_values[0]), 4),
        "top_contributors": [
            {"feature": name, "value": (bool(val) if name.startswith(("sp_", "sex_")) else float(val)),
             "shap_contribution": round(float(contrib), 4)}
            for name, contrib, val in contributions[:5]
        ],
    }
