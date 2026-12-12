"""Precompute every beneficiary's risk score and SHAP explanation in one
batch job, so serving a score is a lookup instead of a model run (ADR-070).

Why: the risk model's inputs are 2008-2009 claims. They do not change
between requests, so computing the same prediction and the same SHAP
values every time someone asks is wasted work. A nightly (or
on-retrain) batch job scores the whole population once and writes the
results to a key-value table; the serving path then reads one row.

    python -m src.model.precompute          # ~4-5 min for 112k beneficiaries

The table is stamped with a fingerprint of the model and calibration files.
If the model is retrained and the cache is not rebuilt, the fingerprints
stop matching and the serving code ignores the stale cache and falls back
to computing live - a wrong-but-fast answer is worse than a slow one.

Storage here is a Parquet file loaded into an in-process dict (sub-ms
lookups, ~20 MB of RAM). In a multi-instance production deployment the
same rows would go into a shared key-value store such as Redis or
Bigtable; the interface (`lookup(desynpuf_id) -> row | None`) stays the same.
"""

from __future__ import annotations

import hashlib
import json
import time

import numpy as np
import pandas as pd

from src.config import CALIBRATION_PATH, MODEL_PATH, RISK_CACHE_PATH
from src.model.features import FEATURE_COLUMNS, build_features

BATCH_SIZE = 5000

_cache: dict[str, dict] | None = None
_cache_fingerprint: str | None = None


def model_fingerprint() -> str:
    """Hash of the exact model + calibration files a cached row came from."""
    h = hashlib.sha256()
    for path in (MODEL_PATH, CALIBRATION_PATH):
        h.update(path.read_bytes())
    return h.hexdigest()[:16]


def build_risk_cache(limit: int | None = None) -> pd.DataFrame:
    """Score and explain every beneficiary in the feature table, then write
    the cache file. `limit` is for tests and quick local runs."""
    from src.model import predict

    started = time.perf_counter()
    con = predict._connect()
    try:
        features = build_features(con)
    finally:
        con.close()
    if limit is not None:
        features = features.head(limit)

    model = predict._load_model()
    calibration = predict._load_calibration()
    explainer = predict._load_explainer()

    X = features[FEATURE_COLUMNS]
    raw = model.predict_proba(X)[:, 1]
    proba = predict.calibrate(raw, calibration)

    shap_values = np.zeros((len(X), len(FEATURE_COLUMNS)))
    base_values = np.zeros(len(X))
    for start in range(0, len(X), BATCH_SIZE):
        chunk = explainer(X.iloc[start:start + BATCH_SIZE])
        shap_values[start:start + BATCH_SIZE] = chunk.values
        base_values[start:start + BATCH_SIZE] = chunk.base_values
        print(f"  SHAP {min(start + BATCH_SIZE, len(X)):,}/{len(X):,}", flush=True)

    out = pd.DataFrame({
        "desynpuf_id": features["desynpuf_id"].values,
        "high_cost_probability": proba,
        "base_value_log_odds": base_values,
    })
    for i, col in enumerate(FEATURE_COLUMNS):
        out[f"value__{col}"] = X[col].astype(float).values
        out[f"shap__{col}"] = shap_values[:, i]
    out["model_fingerprint"] = model_fingerprint()

    RISK_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    out.to_parquet(RISK_CACHE_PATH, index=False)
    reset()
    print(f"Wrote {len(out):,} rows to {RISK_CACHE_PATH} in {time.perf_counter() - started:.1f}s")
    return out


def reset() -> None:
    global _cache, _cache_fingerprint
    _cache = None
    _cache_fingerprint = None


def _load() -> dict[str, dict]:
    """Load the cache once per process. Returns {} (so every lookup falls
    back to live scoring) when the file is missing or was built from a
    different model than the one being served."""
    global _cache, _cache_fingerprint
    if _cache is not None:
        return _cache
    if not RISK_CACHE_PATH.exists():
        _cache = {}
        return _cache
    df = pd.read_parquet(RISK_CACHE_PATH)
    current = model_fingerprint()
    if len(df) == 0 or df["model_fingerprint"].iloc[0] != current:
        print(f"[risk cache] ignoring {RISK_CACHE_PATH.name}: built for a different model "
              f"(rebuild with `python -m src.model.precompute`)")
        _cache = {}
        return _cache
    _cache_fingerprint = current
    _cache = {row["desynpuf_id"]: row for row in df.to_dict(orient="records")}
    return _cache


def lookup(desynpuf_id: str) -> dict | None:
    """One precomputed row, or None if the beneficiary isn't cached."""
    return _load().get(desynpuf_id)


def shap_arrays(row: dict) -> tuple[list[str], np.ndarray, list[float]]:
    """(feature names, SHAP values, feature values) for one cached row."""
    values = np.array([row[f"shap__{c}"] for c in FEATURE_COLUMNS])
    feature_values = [row[f"value__{c}"] for c in FEATURE_COLUMNS]
    return list(FEATURE_COLUMNS), values, feature_values


if __name__ == "__main__":
    build_risk_cache()
    print(json.dumps({"fingerprint": model_fingerprint()}))
