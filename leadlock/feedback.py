"""Closed-Loop Online RL: LinUCB Contextual Bandit + Human-Preference Memory.

Plain-English explanation:
    Leadlock chooses among 4 safe risk-aversion posture arms for the MILP solver:
      - Arm 0 (lean):         risk_multiplier = 0.65 (saves working capital on cheap/stable SKUs)
      - Arm 1 (balanced):     risk_multiplier = 1.00 (default conformal P90 posture)
      - Arm 2 (guarded):      risk_multiplier = 1.30 (extra protection on high-margin / drifting SKUs)
      - Arm 3 (conservative): risk_multiplier = 1.65 (aggressive protection on critical bottlenecks)

    Context vector x (5 features):
      [1.0 (bias), stockout_to_unit_cost_ratio, supplier_cusum_norm, stock_cover_ratio, delay_volatility]

    After a real receipt lands (and after a human Approves / Edits / Rejects),
    LinUCB observes the realized reward (saved dollars minus stockout & edit penalty)
    and updates its linear weights A_a, b_a so it learns which posture fits each SKU profile.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Sequence

import numpy as np


@dataclass(frozen=True)
class StrategyArm:
    index: int
    name: str
    risk_multiplier: float


STRATEGY_ARMS: List[StrategyArm] = [
    StrategyArm(0, "lean", 0.65),
    StrategyArm(1, "balanced", 1.00),
    StrategyArm(2, "guarded", 1.30),
    StrategyArm(3, "conservative", 1.65),
]


class LinUCBBandit:
    """Disjoint LinUCB Contextual Bandit (Li et al., WWW 2010) with clean NumPy updates."""

    def __init__(self, n_features: int = 5, alpha_ucb: float = 0.35, ridge_lambda: float = 1.0):
        self.n_features = n_features
        self.alpha_ucb = alpha_ucb
        self.n_arms = len(STRATEGY_ARMS)
        self.A = [ridge_lambda * np.eye(n_features, dtype=np.float64) for _ in range(self.n_arms)]
        self.b = [np.zeros(n_features, dtype=np.float64) for _ in range(self.n_arms)]
        self.pulls = [0 for _ in range(self.n_arms)]
        self.reward_history: List[float] = []

    @staticmethod
    def build_context(
        unit_cost: float,
        stockout_cost_per_unit: float,
        supplier_cusum: float,
        days_of_stock: float,
        conformal_delay_upper: float,
    ) -> np.ndarray:
        margin_ratio = min(stockout_cost_per_unit / max(unit_cost, 1.0), 10.0) / 10.0
        cusum_norm = min(max(supplier_cusum, 0.0) / 10.0, 1.0)
        cover_pressure = max(0.0, 1.0 - min(days_of_stock, 30.0) / 30.0)
        vol_norm = min(max(conformal_delay_upper, 0.0) / 14.0, 1.0)
        return np.array([1.0, margin_ratio, cusum_norm, cover_pressure, vol_norm], dtype=np.float64)

    def select_arm(self, context: np.ndarray, explore: bool = True) -> StrategyArm:
        x = np.asarray(context, dtype=np.float64).reshape(-1)
        best_score = -1e18
        best_idx = 1  # balanced default tie-breaker

        for idx in range(self.n_arms):
            A_inv = np.linalg.inv(self.A[idx])
            theta = A_inv @ self.b[idx]
            mean_est = float(theta @ x)
            bonus = self.alpha_ucb * float(np.sqrt(max(0.0, float(x @ A_inv @ x)))) if explore else 0.0
            score = mean_est + bonus
            if score > best_score:
                best_score = score
                best_idx = idx

        return STRATEGY_ARMS[best_idx]

    def update(self, arm_index: int, context: np.ndarray, reward: float) -> None:
        x = np.asarray(context, dtype=np.float64).reshape(-1)
        self.A[arm_index] += np.outer(x, x)
        self.b[arm_index] += float(reward) * x
        self.pulls[arm_index] += 1
        self.reward_history.append(float(reward))

    def to_state_dict(self) -> Dict:
        return {
            "n_features": self.n_features,
            "alpha_ucb": self.alpha_ucb,
            "pulls": list(self.pulls),
            "A": [mat.tolist() for mat in self.A],
            "b": [vec.tolist() for vec in self.b],
            "total_updates": len(self.reward_history),
            "recent_mean_reward": round(float(np.mean(self.reward_history[-25:])), 4)
            if self.reward_history else 0.0,
        }

    @classmethod
    def from_state_dict(cls, data: Dict) -> "LinUCBBandit":
        obj = cls(n_features=int(data["n_features"]), alpha_ucb=float(data["alpha_ucb"]))
        obj.pulls = [int(v) for v in data["pulls"]]
        obj.A = [np.array(mat, dtype=np.float64) for mat in data["A"]]
        obj.b = [np.array(vec, dtype=np.float64) for vec in data["b"]]
        return obj


class HumanPreferenceTracker:
    """Tracks buyer Approve / Edit / Reject feedback per supplier to lift zero-edit acceptance."""

    def __init__(self) -> None:
        self.supplier_rejections: Dict[str, int] = {}
        self.supplier_approvals: Dict[str, int] = {}
        self.total_proposals: int = 0
        self.zero_edit_approvals: int = 0

    def record_decision(self, supplier_id: str, decision: str, edited: bool = False) -> None:
        sid = str(supplier_id)
        self.total_proposals += 1
        if decision == "approved":
            self.supplier_approvals[sid] = self.supplier_approvals.get(sid, 0) + 1
            if not edited:
                self.zero_edit_approvals += 1
        elif decision == "rejected":
            self.supplier_rejections[sid] = self.supplier_rejections.get(sid, 0) + 1

    def requires_forced_human_review(self, supplier_id: str) -> bool:
        """If buyer rejected >= 2 proposals for this supplier, disable auto-exec for them."""
        return self.supplier_rejections.get(str(supplier_id), 0) >= 2

    @property
    def zero_edit_acceptance_rate(self) -> float:
        if self.total_proposals == 0:
            return 1.0
        return round(self.zero_edit_approvals / self.total_proposals, 4)
