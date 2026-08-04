"""Train the high-cost-claimant risk model (Phase 10).

Predicts whether a beneficiary's 2010 claims cost alone will land in the
high-cost tier (>=90th percentile of the 2010 cost distribution), from
features built only from 2008-2009 data - see features.py for the
leakage-avoidance reasoning.
"""

from __future__ import annotations

import sys
from pathlib import Path

import duckdb
import numpy as np
import xgboost as xgb
from sklearn.metrics import average_precision_score, roc_auc_score
from sklearn.model_selection import train_test_split

from src.model.features import FEATURE_COLUMNS, build_features, build_target

DB_PATH = Path(__file__).resolve().parents[2] / "data" / "processed" / "insurance_claims.duckdb"
MODEL_PATH = Path(__file__).resolve().parents[2] / "data" / "processed" / "risk_model.json"
RANDOM_SEED = 42


def main() -> None:
    con = duckdb.connect(str(DB_PATH), read_only=True)
    X = build_features(con)
    y, threshold = build_target(con)
    con.close()

    data = X.merge(y, on="desynpuf_id")
    print(f"Training population: {len(data)} beneficiaries, "
          f"high-cost rate: {data['high_cost'].mean():.1%} "
          f"(2010 cost >= ${threshold:,.0f})")

    X_train, X_test, y_train, y_test = train_test_split(
        data[FEATURE_COLUMNS], data["high_cost"],
        test_size=0.2, random_state=RANDOM_SEED, stratify=data["high_cost"],
    )

    scale_pos_weight = (y_train == 0).sum() / (y_train == 1).sum()
    model = xgb.XGBClassifier(
        n_estimators=200,
        max_depth=4,
        learning_rate=0.05,
        scale_pos_weight=scale_pos_weight,
        random_state=RANDOM_SEED,
        eval_metric="aucpr",
    )
    model.fit(X_train, y_train)

    proba = model.predict_proba(X_test)[:, 1]
    auc = roc_auc_score(y_test, proba)
    ap = average_precision_score(y_test, proba)
    print(f"\nTest AUC-ROC: {auc:.3f}")
    print(f"Test average precision (baseline = {y_test.mean():.3f}): {ap:.3f}")

    importances = sorted(
        zip(FEATURE_COLUMNS, model.feature_importances_), key=lambda x: -x[1]
    )
    print("\nTop features (XGBoost gain-based importance, for a quick sanity check —")
    print("SHAP values used for actual per-beneficiary explanations, see predict.py):")
    for name, imp in importances[:8]:
        print(f"  {name}: {imp:.3f}")

    model.save_model(str(MODEL_PATH))
    print(f"\nSaved model to {MODEL_PATH}")


if __name__ == "__main__":
    sys.exit(main())
