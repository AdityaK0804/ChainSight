"""Probabilistic Lead-Time Forecasting & Delayed-Label Online Adaptive Conformal Inference (ACI).

Key invariants:
    1. Single typed feature pipeline (OrderFeatureInput + train-fitted FeatureEncoder) shared
       identically across training, calibration, out-of-time evaluation, and live API inference.
    2. Predictions return and persist the exact raw q90 quantile, conformal margin, upper bound,
       model version, feature schema version, and UTC timestamp.
    3. Online ACI (Gibbs & Candès, NeurIPS 2021) calculates the prediction bound at order-placement
       time and updates alpha_t / residual windows ONLY when the realized receipt arrives — using
       the exact persisted raw q90 and issued bound.
    4. Shock evaluation replays delayed label availability (outcomes enter ACI only at outcome_ts)
       and reports coverage, interval width, and adaptation lag (orders & calendar days) separately.
    5. Model artifacts are trained & versioned offline — never silently retrained inside a request.
"""

from __future__ import annotations

import heapq
import pickle
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional, Tuple

import lightgbm as lgb
import numpy as np
from sklearn.isotonic import IsotonicRegression
from sklearn.metrics import average_precision_score, brier_score_loss, mean_absolute_error, roc_auc_score

from .data_loader import TemporalDatasetSplit
from .features import FEATURE_SCHEMA_VERSION, FeatureEncoder, OrderFeatureInput

ARTIFACT_PATH = Path(__file__).resolve().parent / "artifacts" / "dataco_conformal_model_v2.pkl"
ARTIFACT_FORMAT_VERSION = 2


@dataclass
class DelayPrediction:
    p50_delay_days: float
    p80_delay_days: float
    raw_q90_delay_days: float
    conformal_margin_days: float
    p90_upper_conformal_days: float
    late_probability: float
    alpha_t: float
    risk_label: str
    model_version: str
    feature_schema_version: str
    predicted_at_iso: str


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
        n = len(arr)
        idx = min(int(np.ceil((n + 1) * q_level)) - 1, n - 1)
        return float(np.sort(arr)[max(0, idx)])

    def predict_bound(self, raw_q90: float) -> Tuple[float, float]:
        """Compute (margin, upper_bound) at order placement time."""
        margin = self.current_quantile_margin()
        return margin, float(raw_q90) + margin

    def observe_outcome(
        self,
        actual_delay: float,
        base_upper_pred: float,
        issued_bound: Optional[float] = None,
    ) -> Dict[str, float]:
        """Observe one realized delivery outcome and adapt alpha_t online.

        Uses the exact persisted `issued_bound` from order placement time when provided,
        falling back to `base_upper_pred + current_quantile_margin()` for immediate-stream usage.
        """
        margin_at_update = self.current_quantile_margin()
        bound_used = float(issued_bound) if issued_bound is not None else float(base_upper_pred) + margin_at_update
        err = 1.0 if float(actual_delay) > bound_used else 0.0

        self.total_updates += 1
        self.total_misses += int(err)

        score = float(actual_delay) - float(base_upper_pred)
        self.residuals.append(score)

        # Gibbs & Candès (2021) ACI step
        self.alpha_t = float(np.clip(self.alpha_t + self.gamma * (self.target_alpha - err), 0.01, 0.40))
        return {
            "bound_used": round(bound_used, 4),
            "base_upper_pred": round(float(base_upper_pred), 4),
            "residual_score": round(score, 4),
            "missed": err,
            "new_alpha_t": round(self.alpha_t, 4),
            "new_margin": round(self.current_quantile_margin(), 4),
        }

    def update(
        self,
        actual_delay: float,
        base_upper_pred: float,
        issued_bound: Optional[float] = None,
    ) -> Dict[str, float]:
        """Alias for observe_outcome preserving compatibility with existing callers."""
        return self.observe_outcome(
            actual_delay=actual_delay,
            base_upper_pred=base_upper_pred,
            issued_bound=issued_bound,
        )

    @property
    def empirical_coverage(self) -> float:
        if self.total_updates == 0:
            return 1.0 - self.target_alpha
        return 1.0 - (self.total_misses / self.total_updates)


class ConformalDelayForecaster:
    """Point-in-time LightGBM Quantile + Isotonic + Conformal forecaster with serialized FeatureEncoder."""

    def __init__(
        self,
        target_alpha: float = 0.10,
        random_seed: int = 42,
        model_tag: str = "dataco",
    ):
        self.artifact_format_version = ARTIFACT_FORMAT_VERSION
        self.target_alpha = target_alpha
        self.random_seed = random_seed
        self.model_tag = model_tag
        self.model_version = f"{model_tag}-{FEATURE_SCHEMA_VERSION}-seed{random_seed}"
        self.trained_at_utc: str = ""
        self.encoder: Optional[FeatureEncoder] = None
        self.q50_model: Optional[lgb.LGBMRegressor] = None
        self.q80_model: Optional[lgb.LGBMRegressor] = None
        self.q90_model: Optional[lgb.LGBMRegressor] = None
        self.late_clf: Optional[lgb.LGBMClassifier] = None
        self.calibrator: Optional[IsotonicRegression] = None
        self.static_conformal_margin: float = 1.0
        self.cal_residuals_sample: np.ndarray = np.array([0.0, 1.0, 2.0])
        self.training_metrics: Dict[str, Any] = {}

    def fit(self, split: TemporalDatasetSplit, shock_days: float = 3.5) -> Dict[str, Any]:
        """Train quantile + late-risk models strictly on embargoed train split, calibrate on cal, evaluate on test."""
        common_params = dict(
            n_estimators=180,
            learning_rate=0.06,
            num_leaves=31,
            min_child_samples=40,
            subsample=0.8,
            colsample_bytree=0.8,
            random_state=self.random_seed,
            n_jobs=-1,
            verbose=-1,
        )

        self.encoder = split.encoder
        self.q50_model = lgb.LGBMRegressor(objective="quantile", alpha=0.50, **common_params)
        self.q80_model = lgb.LGBMRegressor(objective="quantile", alpha=0.80, **common_params)
        self.q90_model = lgb.LGBMRegressor(objective="quantile", alpha=1.0 - self.target_alpha, **common_params)
        self.late_clf = lgb.LGBMClassifier(objective="binary", **common_params)

        self.q50_model.fit(split.X_train, split.y_delay_train)
        self.q80_model.fit(split.X_train, split.y_delay_train)
        self.q90_model.fit(split.X_train, split.y_delay_train)
        self.late_clf.fit(split.X_train, split.y_late_train)

        # 1. Isotonic probability calibration strictly on embargoed calibration split
        raw_cal_prob = self.late_clf.predict_proba(split.X_cal)[:, 1]
        self.calibrator = IsotonicRegression(out_of_bounds="clip")
        self.calibrator.fit(raw_cal_prob, split.y_late_cal)

        # 2. Split Conformal upper-bound calibration strictly on embargoed calibration split
        cal_q90 = self.q90_model.predict(split.X_cal)
        cal_scores = split.y_delay_cal - cal_q90
        n_cal = len(cal_scores)
        q_idx = min(int(np.ceil((n_cal + 1) * (1.0 - self.target_alpha))) - 1, n_cal - 1)
        self.static_conformal_margin = float(np.sort(cal_scores)[max(0, q_idx)])
        self.cal_residuals_sample = cal_scores[-500:].astype(np.float64)
        self.trained_at_utc = datetime.now(timezone.utc).isoformat()

        # 3. Strict out-of-time evaluation with delayed-label ACI shock replay
        metrics = self.evaluate_out_of_time(split, shock_days=shock_days)
        self.training_metrics = metrics
        return metrics

    def evaluate_out_of_time(
        self,
        split: TemporalDatasetSplit,
        shock_days: float = 3.5,
        shock_start_frac: float = 0.40,
        aci_gamma: float = 0.06,
        aci_window_size: int = 80,
    ) -> Dict[str, Any]:
        """Evaluate on real out-of-time test split AND under a delayed-label distribution shock."""
        assert self.q50_model and self.q90_model and self.late_clf and self.calibrator

        pred_p50 = self.q50_model.predict(split.X_test)
        pred_q90 = self.q90_model.predict(split.X_test)
        raw_prob = self.late_clf.predict_proba(split.X_test)[:, 1]
        cal_prob = self.calibrator.predict(raw_prob)

        # Line-item metrics
        mae = float(mean_absolute_error(split.y_delay_test, pred_p50))
        auc = float(roc_auc_score(split.y_late_test, cal_prob))
        pr_auc = float(average_precision_score(split.y_late_test, cal_prob))
        brier_raw = float(brier_score_loss(split.y_late_test, raw_prob))
        brier_cal = float(brier_score_loss(split.y_late_test, cal_prob))
        ece_cal = float(expected_calibration_error(split.y_late_test, cal_prob))

        raw_q90_cov = float(np.mean(split.y_delay_test <= pred_q90))
        static_cp_cov = float(np.mean(split.y_delay_test <= (pred_q90 + self.static_conformal_margin)))

        # Distinct-order level metrics (1 observation per distinct Order ID / PO)
        order_metrics = _aggregate_distinct_order_metrics(
            group_ids=split.test_group_ids,
            y_delay=split.y_delay_test,
            y_late=split.y_late_test,
            pred_p50=pred_p50,
            pred_q90=pred_q90,
            cal_prob=cal_prob,
            static_margin=self.static_conformal_margin,
        )

        # Delayed-label shock replay:
        #   - Orders placed at or after shock_start_ts experience +shock_days actual delay
        #     AND their actual outcome timestamp shifts later by +shock_days.
        #   - ACI issues bounds at order_ts and ONLY observes outcomes once outcome_ts < current_order_ts.
        #   - Multi-line orders update ACI ONCE per distinct order group at max(outcome_ts).
        n_test = len(split.y_delay_test)
        shock_start_idx = int(n_test * shock_start_frac)
        shock_start_ts = split.test_order_ts[shock_start_idx] if split.test_order_ts else None

        y_shocked = split.y_delay_test.copy()
        is_post_shock = np.zeros(n_test, dtype=bool)
        for i in range(n_test):
            if shock_start_ts is not None:
                if split.test_order_ts[i] >= shock_start_ts:
                    is_post_shock[i] = True
                    y_shocked[i] += shock_days
            elif i >= shock_start_idx:
                is_post_shock[i] = True
                y_shocked[i] += shock_days

        post_mask = is_post_shock
        raw_cov_under_shock = float(np.mean(y_shocked[post_mask] <= pred_q90[post_mask]))
        static_cov_under_shock = float(
            np.mean(y_shocked[post_mask] <= (pred_q90[post_mask] + self.static_conformal_margin))
        )

        aci = OnlineACIState(target_alpha=self.target_alpha, gamma=aci_gamma, window_size=aci_window_size)
        aci.seed_residuals(self.cal_residuals_sample)

        # Group test line items by distinct order group in chronological order
        order_buckets: Dict[str, List[int]] = {}
        order_sequence: List[str] = []
        for idx in range(n_test):
            gid = split.test_group_ids[idx] if split.test_group_ids else f"ROW-{idx}"
            if gid not in order_buckets:
                order_buckets[gid] = []
                order_sequence.append(gid)
            order_buckets[gid].append(idx)

        # Min-heap of pending order completions: (effective_outcome_ts, gid, actual_delay, raw_q90, issued_bound)
        pending_heap: List[Tuple[datetime, str, float, float, float]] = []
        pre_widths: List[float] = []
        post_widths: List[float] = []
        post_order_hits: List[int] = []
        post_order_ts_list: List[datetime] = []
        post_line_hits = 0
        post_line_total = 0

        for gid in order_sequence:
            idxs = order_buckets[gid]
            group_order_ts = split.test_order_ts[idxs[0]] if split.test_order_ts else datetime(2020, 1, 1)

            # Release ONLY outcomes that have genuinely arrived before this order is placed
            while pending_heap and pending_heap[0][0] < group_order_ts:
                _, _, obs_delay, obs_q90, obs_bound = heapq.heappop(pending_heap)
                aci.observe_outcome(actual_delay=obs_delay, base_upper_pred=obs_q90, issued_bound=obs_bound)

            # Issue bounds for all line items in this order using current ACI state
            line_delays: List[float] = []
            line_q90s: List[float] = []
            line_bounds: List[float] = []
            max_outcome_ts = group_order_ts
            group_is_post = bool(is_post_shock[idxs[0]])

            for i in idxs:
                _, bound_i = aci.predict_bound(float(pred_q90[i]))
                width_i = max(0.0, bound_i - float(pred_p50[i]))
                hit_i = 1 if float(y_shocked[i]) <= bound_i else 0
                if is_post_shock[i]:
                    post_line_hits += hit_i
                    post_line_total += 1
                    post_widths.append(width_i)
                else:
                    pre_widths.append(width_i)

                line_delays.append(float(y_shocked[i]))
                line_q90s.append(float(pred_q90[i]))
                line_bounds.append(bound_i)

                if split.test_outcome_ts:
                    eff_out_ts = split.test_outcome_ts[i] + (
                        timedelta(days=float(shock_days)) if is_post_shock[i] else timedelta(0)
                    )
                    if eff_out_ts > max_outcome_ts:
                        max_outcome_ts = eff_out_ts

            # Order-level hit & single delayed-feedback entry per distinct order
            grp_delay = float(np.mean(line_delays))
            grp_q90 = float(np.mean(line_q90s))
            grp_bound = float(np.mean(line_bounds))
            if group_is_post:
                post_order_hits.append(1 if grp_delay <= grp_bound else 0)
                post_order_ts_list.append(group_order_ts)

            heapq.heappush(pending_heap, (max_outcome_ts, gid, grp_delay, grp_q90, grp_bound))

        # Measure adaptation lag: first rolling 50-order window after shock that recovers >= 0.85 coverage
        recovery_threshold = max(0.50, (1.0 - self.target_alpha) - 0.05)
        lag_window = min(50, max(10, len(post_order_hits) // 5))
        adaptation_lag_orders: Optional[int] = None
        adaptation_lag_days: Optional[float] = None
        post_adaptation_cov: Optional[float] = None

        if len(post_order_hits) >= lag_window:
            arr_hits = np.array(post_order_hits, dtype=np.float64)
            for end_i in range(lag_window, len(arr_hits) + 1):
                win_cov = float(np.mean(arr_hits[end_i - lag_window : end_i]))
                if win_cov >= recovery_threshold:
                    adaptation_lag_orders = int(end_i)
                    if shock_start_ts is not None and end_i - 1 < len(post_order_ts_list):
                        adaptation_lag_days = round(
                            max(0.0, (post_order_ts_list[end_i - 1] - shock_start_ts).total_seconds() / 86400.0),
                            2,
                        )
                    if end_i < len(arr_hits):
                        post_adaptation_cov = round(float(np.mean(arr_hits[end_i:])), 4)
                    else:
                        post_adaptation_cov = round(win_cov, 4)
                    break

        aci_cov_post_shock_line = post_line_hits / max(post_line_total, 1)
        aci_cov_post_shock_order = float(np.mean(post_order_hits)) if post_order_hits else 0.0

        return {
            "dataset": split.metadata["dataset"],
            "dataset_file": split.metadata.get("dataset_file", ""),
            "dataset_sha256": split.metadata.get("dataset_sha256", ""),
            "model_version": self.model_version,
            "feature_schema_version": FEATURE_SCHEMA_VERSION,
            "random_seed": self.random_seed,
            "line_items_train": split.metadata["line_items_train"],
            "line_items_cal": split.metadata["line_items_cal"],
            "line_items_test": split.metadata["line_items_test"],
            "distinct_orders_train": split.metadata["distinct_orders_train"],
            "distinct_orders_cal": split.metadata["distinct_orders_cal"],
            "distinct_orders_test": split.metadata["distinct_orders_test"],
            "embargoed_train_rows": split.metadata["embargoed_train_rows"],
            "embargoed_cal_rows": split.metadata["embargoed_cal_rows"],
            "quarantined_rows": split.metadata["quarantined_rows"],
            "quarantine_reasons": split.metadata["quarantine_reasons"],
            "train_date_range": split.metadata["train_date_range"],
            "cal_date_range": split.metadata["cal_date_range"],
            "test_date_range": split.metadata["test_date_range"],
            "target_coverage": round(1.0 - self.target_alpha, 3),
            # Line-item level out-of-time metrics
            "p50_mae_days": round(mae, 4),
            "late_roc_auc": round(auc, 4),
            "late_pr_auc": round(pr_auc, 4),
            "brier_raw": round(brier_raw, 4),
            "brier_calibrated": round(brier_cal, 4),
            "ece_calibrated": round(ece_cal, 4),
            "nominal_raw_q90_coverage": round(raw_q90_cov, 4),
            "nominal_static_conformal_coverage": round(static_cp_cov, 4),
            # Distinct-order level metrics
            "distinct_order_metrics": order_metrics,
            # Delayed-label shock evaluation (coverage, width, adaptation lag separated!)
            "shock_days_injected": shock_days,
            "shock_delayed_label_replay": True,
            "shock_raw_q90_coverage": round(raw_cov_under_shock, 4),
            "shock_static_conformal_coverage": round(static_cov_under_shock, 4),
            "shock_online_aci_coverage": round(aci_cov_post_shock_line, 4),
            "shock_online_aci_order_coverage": round(aci_cov_post_shock_order, 4),
            "shock_online_aci_post_adaptation_coverage": post_adaptation_cov,
            "shock_adaptation_lag_orders": adaptation_lag_orders,
            "shock_adaptation_lag_days": adaptation_lag_days,
            "aci_mean_interval_width_pre_shock": round(float(np.mean(pre_widths)) if pre_widths else 0.0, 3),
            "aci_mean_interval_width_post_shock": round(float(np.mean(post_widths)) if post_widths else 0.0, 3),
        }

    def predict_order(
        self,
        feature_input: OrderFeatureInput,
        aci_state: Optional[OnlineACIState] = None,
        predicted_at: Optional[datetime] = None,
    ) -> DelayPrediction:
        """Predict quantile delay distribution + conformal arrival upper bound using unified typed features."""
        assert (
            self.encoder
            and self.q50_model
            and self.q80_model
            and self.q90_model
            and self.late_clf
            and self.calibrator
        ), "Forecaster must be fitted or loaded before calling predict_order."

        x = self.encoder.transform_one(feature_input)

        p50 = float(self.q50_model.predict(x)[0])
        p80 = max(p50, float(self.q80_model.predict(x)[0]))
        q90_raw = max(p80, float(self.q90_model.predict(x)[0]))

        if aci_state is not None:
            margin, p90_upper = aci_state.predict_bound(q90_raw)
            alpha_t = aci_state.alpha_t
        else:
            margin = self.static_conformal_margin
            p90_upper = q90_raw + margin
            alpha_t = self.target_alpha

        p90_upper = max(p80, p90_upper)

        raw_prob = float(self.late_clf.predict_proba(x)[0, 1])
        cal_prob = float(np.clip(self.calibrator.predict([raw_prob])[0], 0.001, 0.999))

        label = "low" if cal_prob < 0.35 else ("medium" if cal_prob < 0.65 else "high")
        ts = (predicted_at or datetime.now(timezone.utc)).isoformat()

        return DelayPrediction(
            p50_delay_days=round(p50, 4),
            p80_delay_days=round(p80, 4),
            raw_q90_delay_days=round(q90_raw, 4),
            conformal_margin_days=round(margin, 4),
            p90_upper_conformal_days=round(p90_upper, 4),
            late_probability=round(cal_prob, 4),
            alpha_t=round(alpha_t, 4),
            risk_label=label,
            model_version=self.model_version,
            feature_schema_version=self.encoder.schema_version,
            predicted_at_iso=ts,
        )

    def save(self, path: Path = ARTIFACT_PATH) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "wb") as f:
            pickle.dump(self, f)
        return path

    @classmethod
    def load(cls, artifact_path: Path = ARTIFACT_PATH) -> "ConformalDelayForecaster":
        """Load a pre-trained versioned model artifact (NEVER retrains inside a serving request)."""
        if not artifact_path.exists():
            raise FileNotFoundError(
                f"Pre-trained forecaster artifact not found at {artifact_path}. "
                "Train offline with `.venv/bin/python scripts/train_forecaster.py`."
            )
        with open(artifact_path, "rb") as f:
            obj = pickle.load(f)
        if getattr(obj, "artifact_format_version", None) != ARTIFACT_FORMAT_VERSION:
            raise ValueError(
                f"Forecaster artifact version mismatch at {artifact_path}. "
                "Retrain offline with `.venv/bin/python scripts/train_forecaster.py`."
            )
        if getattr(obj, "encoder", None) is None or obj.encoder.schema_version != FEATURE_SCHEMA_VERSION:
            raise ValueError("Forecaster feature schema version mismatch; retrain offline.")
        return obj


def _aggregate_distinct_order_metrics(
    group_ids: List[str],
    y_delay: np.ndarray,
    y_late: np.ndarray,
    pred_p50: np.ndarray,
    pred_q90: np.ndarray,
    cal_prob: np.ndarray,
    static_margin: float,
) -> Dict[str, Any]:
    """Aggregate line-item predictions to 1 row per distinct Order ID / PO for order-level metrics."""
    if not group_ids:
        return {}
    buckets: Dict[str, List[int]] = {}
    for i, gid in enumerate(group_ids):
        buckets.setdefault(gid, []).append(i)

    ord_y_delay = np.array([float(np.mean(y_delay[idxs])) for idxs in buckets.values()], dtype=np.float64)
    ord_y_late = np.array([1 if np.any(y_late[idxs] > 0) else 0 for idxs in buckets.values()], dtype=np.int32)
    ord_p50 = np.array([float(np.mean(pred_p50[idxs])) for idxs in buckets.values()], dtype=np.float64)
    ord_q90 = np.array([float(np.mean(pred_q90[idxs])) for idxs in buckets.values()], dtype=np.float64)
    ord_prob = np.array([float(np.mean(cal_prob[idxs])) for idxs in buckets.values()], dtype=np.float64)

    has_two_classes = len(np.unique(ord_y_late)) >= 2
    return {
        "n_distinct_orders": len(buckets),
        "p50_mae_days": round(float(mean_absolute_error(ord_y_delay, ord_p50)), 4),
        "late_roc_auc": round(float(roc_auc_score(ord_y_late, ord_prob)), 4) if has_two_classes else None,
        "late_pr_auc": round(float(average_precision_score(ord_y_late, ord_prob)), 4) if has_two_classes else None,
        "brier_calibrated": round(float(brier_score_loss(ord_y_late, ord_prob)), 4),
        "ece_calibrated": round(float(expected_calibration_error(ord_y_late, ord_prob)), 4),
        "nominal_static_conformal_coverage": round(float(np.mean(ord_y_delay <= (ord_q90 + static_margin))), 4),
    }


def expected_calibration_error(y_true: np.ndarray, y_prob: np.ndarray, n_bins: int = 10) -> float:
    bins = np.linspace(0.0, 1.0, n_bins + 1)
    ece = 0.0
    n = len(y_true)
    if n == 0:
        return 0.0
    for b0, b1 in zip(bins[:-1], bins[1:]):
        mask = (y_prob >= b0) & (y_prob < b1 if b1 < 1.0 else y_prob <= b1)
        count = int(np.sum(mask))
        if count > 0:
            ece += (count / n) * abs(float(np.mean(y_true[mask])) - float(np.mean(y_prob[mask])))
    return ece
