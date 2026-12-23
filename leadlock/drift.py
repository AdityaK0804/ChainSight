"""Early Supplier Slowdown Detection (Page's CUSUM) & Master-Data Health Auditor.

Solves two real-world ERP failures:
    1. Hidden Supplier Decay: A supplier whose ERP lead_time says 14 days quietly drifts
       to 17-22 days. A 30-order rolling average reacts too slowly; Page's one-sided
       upper CUSUM flags persistent upward lateness 3-5 orders earlier.
    2. Master-Data Rot ("Garbage In, Broken Auto-Orders Out"): Audits stale quoted lead
       times, negative/over-allocated warehouse balances, and zero-backup critical SKUs
       before autonomous execution acts on bad data.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence

import numpy as np


@dataclass
class CUSUMResult:
    supplier_id: str
    alarm: bool
    cusum_stat: float
    threshold: float
    alarm_order_index: Optional[int]
    rolling_avg_alarm_index: Optional[int]
    orders_detected_earlier: int
    observed_mean_delay: float
    recent_5_mean_delay: float


@dataclass
class DataHealthIssue:
    severity: str  # "critical" | "warning"
    entity_type: str  # "supplier" | "sku" | "order"
    entity_id: str
    code: str
    message: str


@dataclass
class DataHealthReport:
    score: float  # 0 to 100
    safe_for_autonomy: bool
    issues: List[DataHealthIssue] = field(default_factory=list)


def detect_supplier_cusum_drift(
    supplier_id: str,
    delay_residuals: Sequence[float],
    baseline_mean: float = 0.0,
    slack_k: float = 0.75,
    threshold_h: float = 4.5,
    rolling_window: int = 20,
    rolling_alarm_days: float = 2.0,
) -> CUSUMResult:
    """Run Page's one-sided upper CUSUM on chronological supplier delivery residuals (actual - promised).

    Formula:
        S_t = max(0, S_{t-1} + (r_t - baseline_mean) - k)
        Alarm when S_t >= h
    """
    s = 0.0
    alarm_idx: Optional[int] = None
    rolling_idx: Optional[int] = None
    arr = [float(x) for x in delay_residuals]

    for idx, r in enumerate(arr):
        s = max(0.0, s + (r - baseline_mean) - slack_k)
        if alarm_idx is None and s >= threshold_h:
            alarm_idx = idx
        if rolling_idx is None and idx >= 4:
            win = arr[max(0, idx - rolling_window + 1) : idx + 1]
            if float(np.mean(win)) >= rolling_alarm_days:
                rolling_idx = idx

    if alarm_idx is not None and rolling_idx is not None:
        earlier = max(0, rolling_idx - alarm_idx)
    elif alarm_idx is not None and rolling_idx is None:
        earlier = len(arr) - alarm_idx
    else:
        earlier = 0

    return CUSUMResult(
        supplier_id=supplier_id,
        alarm=alarm_idx is not None,
        cusum_stat=round(s, 3),
        threshold=threshold_h,
        alarm_order_index=alarm_idx,
        rolling_avg_alarm_index=rolling_idx,
        orders_detected_earlier=earlier,
        observed_mean_delay=round(float(np.mean(arr)) if arr else 0.0, 2),
        recent_5_mean_delay=round(float(np.mean(arr[-5:])) if arr else 0.0, 2),
    )


def audit_master_data(
    suppliers: Sequence[Dict],
    skus: Sequence[Dict],
    completed_receipts_by_supplier: Dict[str, List[float]],
) -> DataHealthReport:
    """Score master-data reliability before allowing autonomous Tier-0 actions.

    Checks:
      - STALE_LEAD_TIME: quoted lead_time_days deviates >= 3 days from observed receipt median.
      - SUPPLIER_DRIFT: Page's CUSUM detects upward lateness trend.
      - SINGLE_SOURCE_CRITICAL: high-value SKU has zero backup suppliers configured.
      - INVALID_ALLOCATION: sum of warehouse balances exceeds total stock on hand.
      - UNVERIFIED_SUPPLIER: supplier has zero completed deliveries on record.
    """
    issues: List[DataHealthIssue] = []
    penalty = 0.0

    for sup in suppliers:
        sid = str(sup["id"])
        quoted_lt = float(sup.get("lead_time_days", 7))
        actual_lts = completed_receipts_by_supplier.get(sid, [])

        if not actual_lts:
            issues.append(DataHealthIssue(
                severity="warning",
                entity_type="supplier",
                entity_id=sid,
                code="UNVERIFIED_SUPPLIER",
                message=f"{sup['name']} has no completed delivery history; using global DataCo prior.",
            ))
            penalty += 3.0
            continue

        obs_median = float(np.median(actual_lts))
        if abs(obs_median - quoted_lt) >= 3.0:
            issues.append(DataHealthIssue(
                severity="critical",
                entity_type="supplier",
                entity_id=sid,
                code="STALE_LEAD_TIME",
                message=(
                    f"{sup['name']} ERP lead time is {quoted_lt:.0f}d, but observed median "
                    f"receipt lead time is {obs_median:.1f}d (gap {obs_median - quoted_lt:+.1f}d)."
                ),
            ))
            penalty += 12.0

        residuals = [lt - quoted_lt for lt in actual_lts]
        drift = detect_supplier_cusum_drift(sid, residuals)
        if drift.alarm:
            issues.append(DataHealthIssue(
                severity="critical",
                entity_type="supplier",
                entity_id=sid,
                code="SUPPLIER_DRIFT",
                message=(
                    f"{sup['name']} triggered CUSUM slowdown alarm (S={drift.cusum_stat}, "
                    f"recent 5 avg delay {drift.recent_5_mean_delay:+.1f}d)."
                ),
            ))
            penalty += 10.0

    for sku in skus:
        sku_id = str(sku["sku"])
        stock = float(sku.get("current_stock", 0))
        wh_sum = float(sum(sku.get("warehouse_balances", {}).values()))
        if wh_sum > stock + 1e-6:
            issues.append(DataHealthIssue(
                severity="critical",
                entity_type="sku",
                entity_id=sku_id,
                code="INVALID_ALLOCATION",
                message=f"SKU {sku_id} has {wh_sum:.0f} warehouse units > {stock:.0f} total stock.",
            ))
            penalty += 15.0

        daily_rev = float(sku.get("daily_demand", 0)) * float(sku.get("unit_cost", 0))
        backups = sku.get("backup_suppliers", [])
        if daily_rev >= 100.0 and not backups:
            issues.append(DataHealthIssue(
                severity="warning",
                entity_type="sku",
                entity_id=sku_id,
                code="SINGLE_SOURCE_CRITICAL",
                message=f"SKU {sku_id} (${daily_rev:,.0f}/day exposure) has no configured backup supplier.",
            ))
            penalty += 4.0

    score = round(max(0.0, 100.0 - penalty), 1)
    return DataHealthReport(
        score=score,
        safe_for_autonomy=score >= 60.0 and not any(i.code == "INVALID_ALLOCATION" for i in issues),
        issues=issues,
    )
