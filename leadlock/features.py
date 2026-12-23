"""Unified, typed feature schema and train-fitted encoder shared by training and live inference.

Eliminates train/serving skew by guaranteeing that every feature used to train
ConformalDelayForecaster is also explicitly supplied by the live Leadlock API
(no hardcoded category/market/region/time placeholders at serving time).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Dict, List, Sequence, Tuple

import numpy as np

FEATURE_SCHEMA_VERSION = "v2.0-pit-12"

FEATURE_NAMES: Tuple[str, ...] = (
    "scheduled_days",
    "shipping_mode_idx",
    "corridor_region_idx",
    "product_category_idx",
    "quantity_log",
    "unit_price_log",
    "order_total_log",
    "order_month",
    "order_dow",
    "pit_corridor_mode_late_rate",
    "pit_corridor_mode_mean_delay",
    "pit_corridor_mode_count_log",
)

# Constant uninformative Bayesian prior for point-in-time expanding history.
# Using fixed constants guarantees strict causal invariance: mutating any future
# outcome at timestamp t2 >= t1 produces bit-for-bit identical features at t1.
PIT_PRIOR_LATE_RATE = 0.50
PIT_PRIOR_MEAN_DELAY = 0.0
PIT_PRIOR_WEIGHT = 10.0


@dataclass(frozen=True)
class OrderFeatureInput:
    """Typed feature record shared identically between offline datasets and live POs."""

    scheduled_days: float
    shipping_mode: str
    corridor_region: str
    product_category: str
    quantity: float
    unit_price: float
    order_total: float
    order_month: int
    order_dow: int
    pit_corridor_mode_late_rate: float = PIT_PRIOR_LATE_RATE
    pit_corridor_mode_mean_delay: float = PIT_PRIOR_MEAN_DELAY
    pit_corridor_mode_count: float = 0.0


def compute_pit_history_stats(
    completed_delays: Sequence[float],
    prior_late_rate: float = PIT_PRIOR_LATE_RATE,
    prior_mean_delay: float = PIT_PRIOR_MEAN_DELAY,
    prior_weight: float = PIT_PRIOR_WEIGHT,
) -> Tuple[float, float, float]:
    """Compute Bayesian-smoothed point-in-time (late_rate, mean_delay, count) from completed outcomes."""
    cnt = float(len(completed_delays))
    if cnt <= 0.0:
        return prior_late_rate, prior_mean_delay, 0.0
    late_sum = sum(1.0 for d in completed_delays if float(d) > 0.0)
    delay_sum = sum(float(d) for d in completed_delays)
    late_rate = (late_sum + prior_weight * prior_late_rate) / (cnt + prior_weight)
    mean_delay = (delay_sum + prior_weight * prior_mean_delay) / (cnt + prior_weight)
    return float(late_rate), float(mean_delay), cnt


class FeatureEncoder:
    """Train-fitted categorical & numeric feature encoder serialized with model artifacts."""

    def __init__(self, schema_version: str = FEATURE_SCHEMA_VERSION) -> None:
        self.schema_version = schema_version
        self.feature_names: Tuple[str, ...] = FEATURE_NAMES
        self.shipping_mode_vocab: Dict[str, int] = {}
        self.corridor_region_vocab: Dict[str, int] = {}
        self.product_category_vocab: Dict[str, int] = {}
        self.fitted: bool = False

    def fit(self, records: Sequence[OrderFeatureInput]) -> "FeatureEncoder":
        """Fit all categorical vocabularies strictly on training records."""
        self.shipping_mode_vocab = {}
        self.corridor_region_vocab = {}
        self.product_category_vocab = {}

        for rec in records:
            mode = (rec.shipping_mode or "Unknown").strip()
            region = (rec.corridor_region or "Unknown").strip()
            cat = (rec.product_category or "Unknown").strip()
            if mode not in self.shipping_mode_vocab:
                self.shipping_mode_vocab[mode] = len(self.shipping_mode_vocab)
            if region not in self.corridor_region_vocab:
                self.corridor_region_vocab[region] = len(self.corridor_region_vocab)
            if cat not in self.product_category_vocab:
                self.product_category_vocab[cat] = len(self.product_category_vocab)

        self.fitted = True
        return self

    def _encode_row(self, rec: OrderFeatureInput) -> List[float]:
        if not self.fitted:
            raise RuntimeError("FeatureEncoder must be fitted on training data before transform.")
        mode = (rec.shipping_mode or "Unknown").strip()
        region = (rec.corridor_region or "Unknown").strip()
        cat = (rec.product_category or "Unknown").strip()

        mode_idx = float(self.shipping_mode_vocab.get(mode, len(self.shipping_mode_vocab)))
        region_idx = float(self.corridor_region_vocab.get(region, len(self.corridor_region_vocab)))
        cat_idx = float(self.product_category_vocab.get(cat, len(self.product_category_vocab)))

        qty = max(float(rec.quantity), 0.0)
        unit_p = max(float(rec.unit_price), 0.01)
        total = max(float(rec.order_total), 0.01)
        month = int(max(1, min(12, rec.order_month)))
        dow = int(max(0, min(6, rec.order_dow)))
        late_rate = float(np.clip(rec.pit_corridor_mode_late_rate, 0.0, 1.0))
        mean_delay = float(rec.pit_corridor_mode_mean_delay)
        cnt_log = math.log1p(max(float(rec.pit_corridor_mode_count), 0.0))

        return [
            float(rec.scheduled_days),
            mode_idx,
            region_idx,
            cat_idx,
            math.log1p(qty),
            math.log1p(unit_p),
            math.log1p(total),
            float(month),
            float(dow),
            late_rate,
            mean_delay,
            cnt_log,
        ]

    def transform_one(self, rec: OrderFeatureInput) -> np.ndarray:
        return np.array([self._encode_row(rec)], dtype=np.float32)

    def transform_batch(self, records: Sequence[OrderFeatureInput]) -> np.ndarray:
        if not records:
            return np.zeros((0, len(self.feature_names)), dtype=np.float32)
        return np.array([self._encode_row(r) for r in records], dtype=np.float32)

    def to_schema_dict(self) -> Dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "feature_names": list(self.feature_names),
            "n_features": len(self.feature_names),
            "shipping_mode_vocab_size": len(self.shipping_mode_vocab),
            "corridor_region_vocab_size": len(self.corridor_region_vocab),
            "product_category_vocab_size": len(self.product_category_vocab),
            "prior_late_rate": PIT_PRIOR_LATE_RATE,
            "prior_mean_delay": PIT_PRIOR_MEAN_DELAY,
            "prior_weight": PIT_PRIOR_WEIGHT,
        }
