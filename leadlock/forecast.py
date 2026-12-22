"""Probabilistic Lead-Time Forecasting & Adaptive Conformal Inference (ACI).

Why Conformal Prediction instead of plain ML point estimates?
    A plain model predicts "delay = +1.4 days", which collapses during port congestion
    or supplier disruptions. Split Conformalized Quantile Regression (CQR) calibrates
    finite-sample prediction intervals, and Online Adaptive Conformal Inference
    (Gibbs & Candès, NeurIPS 2021) updates alpha_t after every realized receipt:

        err_t   = 1 if actual_delay > predicted_upper_bound else 0
        alpha_{t+1} = clip(alpha_t + gamma * (target_alpha - err_t), 0.01, 0.40)

    When a supplier starts slipping, the arrival safety bound automatically widens
    within a few orders; when they stabilize, it tightens back to free working capital.
"""

from __future__ import annotations

import pickle
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Deque, Dict, List, Optional, Tuple

import lightgbm as lgb
import numpy as np
from sklearn.isotonic import IsotonicRegression
from sklearn.metrics import brier_score_loss, mean_absolute_error, roc_auc_score

from .data_loader import DEFAULT_DATACO_PATH, FEATURE_NAMES, TemporalDatasetSplit, load_dataco_temporal

ARTIFACT_PATH = Path(__file__).resolve().parent / "artifacts" / "dataco_conformal_model.pkl"


@dataclass
class DelayPrediction:
    p50_delay_days: float
    p80_delay_days: float
    p90_upper_conformal_days: float
    late_probability: float
    conformal_margin_days: float
    alpha_t: float
    risk_label: str


@dataclass
class OnlineACIState:
    """Per-tenant / per-supplier Online Adaptive Conformal Inference tracker."""

    target_alpha: float = 0.10
    gamma: float = 0.05
    window_size: int = 80
    alpha_t: float = 0.10
    residuals: Deque[float] = field(default_factory=lambda: deque(maxlen=80))
    total_updates: int = 0
    total_misses: int = 0

    def seed_residuals(self, cal_residuals: np.ndarray) -> None:
        tail = cal_residuals[-self.window_size :]
        self.residuals = deque([float(v) for v in tail], maxlen=self.window_size)

    def current_quantile_margin(self) -> float:
        if not self.residuals:
            return 1.5
        arr = np.asarray(self.residuals, dtype=np.float64)
        q_level = float(np.clip(1.0 - self.alpha_t, 0.50, 0.995))
        # Finite-sample conformal quantile: ceil((n+1)*(1-alpha))/n
        n = len(arr)
        idx = min(int(np.ceil((n + 1) * q_level)) - 1, n - 1)
        return float(np.sort(arr)[max(0, idx)])

    def update(self, actual_delay: float, base_upper_pred: float) -> Dict[str, float]:
        """Observe one realized delivery and adapt alpha_t online."""
        margin_used = self.current_quantile_margin()
        bound_used = base_upper_pred + margin_used
        err = 1.0 if actual_delay > bound_used else 0.0

        self.total_updates += 1
        self.total_misses += int(err)

        # Residual score for one-sided upper bound: y - q_hat_upper
        score = float(actual_delay - base_upper_pred)
        self.residuals.append(score)

        # Gibbs & Candès (2021) ACI update rule
        self.alpha_t = float(np.clip(self.alpha_t + self.gamma * (self.target_alpha - err), 0.01, 0.40))
        return {
            "bound_used": bound_used,
            "missed": err,
            "new_alpha_t": self.alpha_t,
            "new_margin": self.current_quantile_margin(),
        }

    @property
    def empirical_coverage(self) -> float:
        if self.total_updates == 0:
            return 1.0 - self.target_alpha
        return 1.0 - (self.total_misses / self.total_updates)


class ConformalDelayForecaster:
    """Global Prior trained on 180k real DataCo orders + Online ACI per supplier."""

    def __init__(self, target_alpha: float = 0.10):
        self.target_alpha = target_alpha
        self.q50_model: Optional[lgb.LGBMRegressor] = None
        self.q80_model: Optional[lgb.LGBMRegressor] = None
        self.q90_model: Optional[lgb.LGBMRegressor] = None
        self.late_clf: Optional[lgb.LGBMClassifier] = None
        self.calibrator: Optional[IsotonicRegression] = None
        self.static_conformal_margin: float = 1.0
        self.cal_residuals_sample: np.ndarray = np.array([0.0, 1.0, 2.0])
        self.region_vocab: Dict[str, int] = {}
        self.category_vocab: Dict[str, int] = {}
        self.training_metrics: Dict[str, object] = {}

    def fit(self, split: TemporalDatasetSplit) -> Dict[str, object]:
        """Train quantile + late-risk models on train split, calibrate on cal split, evaluate on test split."""
        common_params = dict(
            n_estimators=180,
            learning_rate=0.06,
            num_leaves=31,
            min_child_samples=40,
            subsample=0.8,
            colsample_bytree=0.8,
            random_state=42,
            n_jobs=-1,
            verbose=-1,
        )

        self.q50_model = lgb.LGBMRegressor(objective="quantile", alpha=0.50, **common_params)
        self.q80_model = lgb.LGBMRegressor(objective="quantile", alpha=0.80, **common_params)
        self.q90_model = lgb.LGBMRegressor(objective="quantile", alpha=1.0 - self.target_alpha, **common_params)
        self.late_clf = lgb.LGBMClassifier(objective="binary", **common_params)

        self.q50_model.fit(split.X_train, split.y_delay_train)
        self.q80_model.fit(split.X_train, split.y_delay_train)
        self.q90_model.fit(split.X_train, split.y_delay_train)
        self.late_clf.fit(split.X_train, split.y_late_train)

        # 1. Isotonic probability calibration strictly on calibration split
        raw_cal_prob = self.late_clf.predict_proba(split.X_cal)[:, 1]
        self.calibrator = IsotonicRegression(out_of_bounds="clip")
        self.calibrator.fit(raw_cal_prob, split.y_late_cal)

        # 2. Split Conformal upper-bound calibration strictly on calibration split
        cal_q90 = self.q90_model.predict(split.X_cal)
        cal_scores = split.y_delay_cal - cal_q90
        n_cal = len(cal_scores)
        q_idx = min(int(np.ceil((n_cal + 1) * (1.0 - self.target_alpha))) - 1, n_cal - 1)
        self.static_conformal_margin = float(np.sort(cal_scores)[max(0, q_idx)])
        self.cal_residuals_sample = cal_scores[-500:].astype(np.float64)

        self.region_vocab = dict(split.metadata["region_vocab"])
        self.category_vocab = dict(split.metadata["category_vocab"])

        # 3. Strict out-of-time evaluation on untouched test split
        metrics = self.evaluate_out_of_time(split)
        self.training_metrics = metrics
        return metrics

    def evaluate_out_of_time(
        self,
        split: TemporalDatasetSplit,
        shock_days: float = 3.5,
        shock_start_frac: float = 0.40,
    ) -> Dict[str, object]:
        """Evaluate on real out-of-time test split AND under a mid-stream distribution shock."""
        assert self.q50_model and self.q90_model and self.late_clf and self.calibrator

        pred_p50 = self.q50_model.predict(split.X_test)
        pred_q90 = self.q90_model.predict(split.X_test)
        raw_prob = self.late_clf.predict_proba(split.X_test)[:, 1]
        cal_prob = self.calibrator.predict(raw_prob)

        # Point & probability accuracy on real out-of-time orders
        mae = float(mean_absolute_error(split.y_delay_test, pred_p50))
        auc = float(roc_auc_score(split.y_late_test, cal_prob))
        brier_raw = float(brier_score_loss(split.y_late_test, raw_prob))
        brier_cal = float(brier_score_loss(split.y_late_test, cal_prob))
        ece_cal = float(_expected_calibration_error(split.y_late_test, cal_prob))

        # Coverage on nominal out-of-time test set
        raw_q90_cov = float(np.mean(split.y_delay_test <= pred_q90))
        static_cp_cov = float(np.mean(split.y_delay_test <= (pred_q90 + self.static_conformal_margin)))

        # Distribution-shift shock test (simulates sudden port/corridor +3.5 day shock)
        n_test = len(split.y_delay_test)
        shock_start = int(n_test * shock_start_frac)
        y_shocked = split.y_delay_test.copy()
        y_shocked[shock_start:] += shock_days

        static_cov_under_shock = float(
            np.mean(y_shocked[shock_start:] <= (pred_q90[shock_start:] + self.static_conformal_margin))
        )
        raw_cov_under_shock = float(np.mean(y_shocked[shock_start:] <= pred_q90[shock_start:]))

        # Run Online Adaptive Conformal Inference (ACI) through the exact same shocked stream
        aci = OnlineACIState(target_alpha=self.target_alpha, gamma=0.06, window_size=80)
        aci.seed_residuals(self.cal_residuals_sample)
        aci_hits_post_shock = 0
        aci_post_count = 0
        aci_widths_pre = []
        aci_widths_post = []

        for idx in range(n_test):
            res = aci.update(float(y_shocked[idx]), float(pred_q90[idx]))
            width = max(0.0, res["bound_used"] - float(pred_p50[idx]))
            if idx >= shock_start:
                aci_hits_post_shock += int(res["missed"] == 0.0)
                aci_post_count += 1
                aci_widths_post.append(width)
            else:
                aci_widths_pre.append(width)

        aci_cov_under_shock = aci_hits_post_shock / max(aci_post_count, 1)

        return {
            "dataset": split.metadata["dataset"],
            "train_orders": split.metadata["train_orders"],
            "calibration_orders": split.metadata["calibration_orders"],
            "test_orders": split.metadata["test_orders"],
            "train_date_range": split.metadata["train_date_range"],
            "test_date_range": split.metadata["test_date_range"],
            "target_coverage": round(1.0 - self.target_alpha, 3),
            "p50_mae_days": round(mae, 4),
            "late_roc_auc": round(auc, 4),
            "brier_raw": round(brier_raw, 4),
            "brier_calibrated": round(brier_cal, 4),
            "ece_calibrated": round(ece_cal, 4),
            "nominal_raw_q90_coverage": round(raw_q90_cov, 4),
            "nominal_static_conformal_coverage": round(static_cp_cov, 4),
            "shock_days_injected": shock_days,
            "shock_raw_q90_coverage": round(raw_cov_under_shock, 4),
            "shock_static_conformal_coverage": round(static_cov_under_shock, 4),
            "shock_online_aci_coverage": round(aci_cov_under_shock, 4),
            "aci_mean_interval_width_pre_shock": round(float(np.mean(aci_widths_pre)), 3),
            "aci_mean_interval_width_post_shock": round(float(np.mean(aci_widths_post)), 3),
        }

    def predict_order(
        self,
        scheduled_days: float,
        shipping_mode_idx: int = 3,
        market_idx: int = 3,
        quantity: float = 100.0,
        unit_price: float = 25.0,
        supplier_late_rate: float = 0.20,
        supplier_mean_delay: float = 1.0,
        month: int = 6,
        dow: int = 2,
        aci_state: Optional[OnlineACIState] = None,
    ) -> DelayPrediction:
        """Predict quantile delay distribution + conformal arrival upper bound for one PO."""
        assert self.q50_model and self.q80_model and self.q90_model and self.late_clf and self.calibrator

        x = np.array(
            [[
                float(scheduled_days),
                float(shipping_mode_idx),
                float(market_idx),
                0.0,
                0.0,
                1.0,
                0.0,
                float(quantity),
                float(np.log1p(max(unit_price, 0.01))),
                float(np.log1p(max(unit_price * quantity, 0.01))),
                float(month),
                float(dow),
                12.0,
                float(np.clip(supplier_late_rate, 0.0, 1.0)),
                float(supplier_mean_delay),
            ]],
            dtype=np.float32,
        )

        p50 = float(self.q50_model.predict(x)[0])
        p80 = max(p50, float(self.q80_model.predict(x)[0]))
        q90_raw = max(p80, float(self.q90_model.predict(x)[0]))

        margin = aci_state.current_quantile_margin() if aci_state is not None else self.static_conformal_margin
        alpha_t = aci_state.alpha_t if aci_state is not None else self.target_alpha

        # Blend global prior with tenant's observed supplier mean delay if supplier is severely degrading
        supplier_shift = max(0.0, supplier_mean_delay - 1.0) * 0.55
        p90_upper = max(p80, q90_raw + margin + supplier_shift)

        raw_prob = float(self.late_clf.predict_proba(x)[0, 1])
        cal_prob = float(self.calibrator.predict([raw_prob])[0])
        # Adjust probability smoothly with observed tenant supplier late rate
        blended_prob = float(np.clip(0.65 * cal_prob + 0.35 * supplier_late_rate, 0.01, 0.99))

        label = "low" if blended_prob < 0.35 else ("medium" if blended_prob < 0.65 else "high")
        return DelayPrediction(
            p50_delay_days=round(p50 + supplier_shift * 0.5, 2),
            p80_delay_days=round(p80 + supplier_shift * 0.75, 2),
            p90_upper_conformal_days=round(p90_upper, 2),
            late_probability=round(blended_prob, 4),
            conformal_margin_days=round(margin, 2),
            alpha_t=round(alpha_t, 4),
            risk_label=label,
        )

    def save(self, path: Path = ARTIFACT_PATH) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "wb") as f:
            pickle.dump(self, f)
        return path

    @classmethod
    def load_or_train(
        cls,
        artifact_path: Path = ARTIFACT_PATH,
        dataco_path: Path = DEFAULT_DATACO_PATH,
        force_retrain: bool = False,
    ) -> "ConformalDelayForecaster":
        if artifact_path.exists() and not force_retrain:
            with open(artifact_path, "rb") as f:
                return pickle.load(f)
        split = load_dataco_temporal(dataco_path)
        model = cls(target_alpha=0.10)
        model.fit(split)
        model.save(artifact_path)
        return model


def _expected_calibration_error(y_true: np.ndarray, y_prob: np.ndarray, n_bins: int = 10) -> float:
    bins = np.linspace(0.0, 1.0, n_bins + 1)
    ece = 0.0
    n = len(y_true)
    for b0, b1 in zip(bins[:-1], bins[1:]):
        mask = (y_prob >= b0) & (y_prob < b1 if b1 < 1.0 else y_prob <= b1)
        count = int(np.sum(mask))
        if count > 0:
            ece += (count / n) * abs(float(np.mean(y_true[mask])) - float(np.mean(y_prob[mask])))
    return ece
