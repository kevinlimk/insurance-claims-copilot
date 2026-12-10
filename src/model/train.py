"""Train the high-cost-claimant risk model (Phase 10, calibrated in ADR-041).

Predicts whether a beneficiary's 2010 claims cost alone will land in the
high-cost tier (>=90th percentile of the 2010 cost distribution), from
features built only from 2008-2009 data - see features.py for the
leakage-avoidance reasoning.

Three-way split: the XGBoost model is fit on `train`, an isotonic
calibration map is fit on the model's scores for `calib`, and every
reported metric comes from `test`, which neither step has seen. Without
calibration the scale_pos_weight-balanced model's raw scores averaged
~42% against a true 10% base rate - see docs/DECISIONS.md ADR-041.
"""

from __future__ import annotations

import json
import sys

import duckdb
import numpy as np
import xgboost as xgb
from sklearn.isotonic import IsotonicRegression
from sklearn.metrics import average_precision_score, brier_score_loss, roc_auc_score
from sklearn.model_selection import train_test_split

from src.config import CALIBRATION_PATH, DB_PATH, MODEL_PATH
from src.model.features import FEATURE_COLUMNS, build_features, build_target

RANDOM_SEED = 42


def calibration_table(y_true: np.ndarray, proba: np.ndarray, n_bins: int = 5) -> list[dict]:
    """Mean predicted vs actual rate per predicted-probability quantile bin."""
    # Bin by rank, not by quantile edges: isotonic output has many tied
    # values, which makes quantile edges collapse into uneven bins.
    ranks = np.argsort(np.argsort(proba, kind="stable"), kind="stable")
    bins = ranks * n_bins // len(proba)
    return [
        {
            "bin": b,
            "n": int((bins == b).sum()),
            "mean_predicted": float(proba[bins == b].mean()),
            "actual_rate": float(y_true[bins == b].mean()),
        }
        for b in range(n_bins)
        if (bins == b).any()
    ]


def main() -> None:
    con = duckdb.connect(str(DB_PATH), read_only=True)
    X = build_features(con)
    y, threshold = build_target(con)
    con.close()

    data = X.merge(y, on="desynpuf_id")
    base_rate = float(data["high_cost"].mean())
    print(f"Training population: {len(data)} beneficiaries, "
          f"high-cost rate: {base_rate:.1%} (2010 cost >= ${threshold:,.0f})")

    train, rest = train_test_split(
        data, test_size=0.4, random_state=RANDOM_SEED, stratify=data["high_cost"],
    )
    calib, test = train_test_split(
        rest, test_size=0.5, random_state=RANDOM_SEED, stratify=rest["high_cost"],
    )

    y_train = train["high_cost"]
    scale_pos_weight = (y_train == 0).sum() / (y_train == 1).sum()
    model = xgb.XGBClassifier(
        n_estimators=200,
        max_depth=4,
        learning_rate=0.05,
        scale_pos_weight=scale_pos_weight,
        random_state=RANDOM_SEED,
        eval_metric="aucpr",
    )
    model.fit(train[FEATURE_COLUMNS], y_train)

    isotonic = IsotonicRegression(out_of_bounds="clip", y_min=0.0, y_max=1.0)
    isotonic.fit(model.predict_proba(calib[FEATURE_COLUMNS])[:, 1], calib["high_cost"])

    y_test = test["high_cost"].to_numpy()
    raw_test = model.predict_proba(test[FEATURE_COLUMNS])[:, 1]
    cal_test = isotonic.predict(raw_test)

    print(f"\nTest AUC-ROC: {roc_auc_score(y_test, cal_test):.3f}")
    print(f"Test average precision (baseline = {y_test.mean():.3f}): "
          f"{average_precision_score(y_test, cal_test):.3f}")
    print(f"Test Brier score: raw {brier_score_loss(y_test, raw_test):.4f} -> "
          f"calibrated {brier_score_loss(y_test, cal_test):.4f}")
    print(f"Test mean predicted: raw {raw_test.mean():.3f}, calibrated {cal_test.mean():.3f} "
          f"(actual {y_test.mean():.3f})")
    print("\nCalibration on test (calibrated probabilities, quintile bins):")
    for row in calibration_table(y_test, cal_test):
        print(f"  bin {row['bin']}: n={row['n']:>6}  predicted {row['mean_predicted']:.3f}  "
              f"actual {row['actual_rate']:.3f}")

    # Population band cutoffs: where a calibrated prediction ranks against
    # every scored beneficiary. Kept separate from the guideline's cost
    # tiers on purpose (ADR-041).
    all_cal = isotonic.predict(model.predict_proba(data[FEATURE_COLUMNS])[:, 1])
    band_cutoffs = {
        "top_10_pct": float(np.quantile(all_cal, 0.90)),
        "top_25_pct": float(np.quantile(all_cal, 0.75)),
    }

    importances = sorted(zip(FEATURE_COLUMNS, model.feature_importances_), key=lambda x: -x[1])
    print("\nTop features (XGBoost gain-based importance, for a quick sanity check -")
    print("SHAP values used for actual per-beneficiary explanations, see predict.py):")
    for name, imp in importances[:8]:
        print(f"  {name}: {imp:.3f}")

    model.save_model(str(MODEL_PATH))
    CALIBRATION_PATH.write_text(json.dumps({
        "method": "isotonic",
        "isotonic_x": isotonic.X_thresholds_.tolist(),
        "isotonic_y": isotonic.y_thresholds_.tolist(),
        "base_rate": round(base_rate, 4),
        "band_cutoffs": band_cutoffs,
        "test_metrics": {
            "auc_roc": roc_auc_score(y_test, cal_test),
            "average_precision": average_precision_score(y_test, cal_test),
            "brier_raw": brier_score_loss(y_test, raw_test),
            "brier_calibrated": brier_score_loss(y_test, cal_test),
        },
    }, indent=2))
    print(f"\nSaved model to {MODEL_PATH}")
    print(f"Saved calibration to {CALIBRATION_PATH}")
    print(f"Band cutoffs (calibrated probability): {band_cutoffs}")


if __name__ == "__main__":
    sys.exit(main())
