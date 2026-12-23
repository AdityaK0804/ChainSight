"""Point-in-time, group-disjoint, embargoed supply-chain dataset loaders (DataCo & USAID SCMS).

Leakage controls enforced by construction:
    1. Invalid, missing, or inverted timestamps (outcome < order) are explicitly quarantined
       and counted — never silently mapped to a fallback date.
    2. Line items are grouped by Order ID (DataCo) or PO/SO # (SCMS). Groups never cross
       train / calibration / test boundaries, and split boundaries snap to strict order-timestamp
       cutoffs so max(train_order_ts) < min(cal_order_ts) and max(cal_order_ts) < min(test_order_ts).
    3. Point-in-time history features are built via an event-driven min-heap of COMPLETED order
       outcomes only: when encoding any order at timestamp t, only distinct prior orders whose
       outcome_ts < t are popped into history state. Outstanding orders and sibling line items
       from the same order can never leak into features.
    4. Label embargo: any training row whose outcome_ts >= train_cutoff_ts (min cal order_ts) is
       excluded from training, and any calibration row whose outcome_ts >= cal_cutoff_ts
       (min test order_ts) is excluded from calibration.
    5. FeatureEncoder vocabularies are fit strictly on non-embargoed training rows and shared
       identically with production inference.
"""

from __future__ import annotations

import csv
import hashlib
import heapq
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from .features import (
    FEATURE_NAMES,
    PIT_PRIOR_LATE_RATE,
    PIT_PRIOR_MEAN_DELAY,
    PIT_PRIOR_WEIGHT,
    FeatureEncoder,
    OrderFeatureInput,
)

DEFAULT_DATACO_PATH = Path(__file__).resolve().parent.parent / "data" / "DataCoSupplyChainDataset.csv"
DEFAULT_SCMS_PATH = Path(__file__).resolve().parent.parent / "data" / "SCMS_Delivery_History_Dataset.csv"

SHIPPING_MODES = ("Same Day", "First Class", "Second Class", "Standard Class")
SCMS_MODES = ("Air", "Air Charter", "Truck", "Ocean")


@dataclass
class RawOrderRow:
    group_id: str
    order_ts: datetime
    outcome_ts: datetime
    scheduled_days: float
    delay_days: float
    is_late: int
    shipping_mode: str
    corridor_region: str
    product_category: str
    quantity: float
    unit_price: float
    order_total: float


@dataclass
class TemporalDatasetSplit:
    X_train: np.ndarray
    y_delay_train: np.ndarray
    y_late_train: np.ndarray
    X_cal: np.ndarray
    y_delay_cal: np.ndarray
    y_late_cal: np.ndarray
    X_test: np.ndarray
    y_delay_test: np.ndarray
    y_late_test: np.ndarray
    feature_names: List[str]
    encoder: FeatureEncoder
    metadata: Dict[str, Any]
    empirical_delays_by_mode: Dict[str, np.ndarray]
    all_test_regions: List[str]
    all_test_modes: List[str]
    # Point-in-time timestamps & group IDs for delayed-label ACI evaluation and leakage audits
    train_group_ids: List[str] = field(default_factory=list)
    cal_group_ids: List[str] = field(default_factory=list)
    test_group_ids: List[str] = field(default_factory=list)
    train_order_ts: List[datetime] = field(default_factory=list)
    train_outcome_ts: List[datetime] = field(default_factory=list)
    cal_order_ts: List[datetime] = field(default_factory=list)
    cal_outcome_ts: List[datetime] = field(default_factory=list)
    test_order_ts: List[datetime] = field(default_factory=list)
    test_outcome_ts: List[datetime] = field(default_factory=list)
    # Raw typed inputs (useful for baseline evaluators and regression checks)
    train_inputs: List[OrderFeatureInput] = field(default_factory=list)
    cal_inputs: List[OrderFeatureInput] = field(default_factory=list)
    test_inputs: List[OrderFeatureInput] = field(default_factory=list)


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _parse_dataco_date(raw: str) -> Optional[datetime]:
    s = (raw or "").strip()
    if not s:
        return None
    for fmt in ("%m/%d/%Y %H:%M", "%Y-%m-%d %H:%M:%S", "%m/%d/%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    return None


def _parse_scms_date(raw: str) -> Optional[datetime]:
    s = (raw or "").strip()
    low = s.lower()
    if not s or "not" in low or "pre-" in low or "n/a" in low or "rdc" in low:
        return None
    for fmt in ("%d-%b-%y", "%m/%d/%y", "%Y-%m-%d", "%d-%b-%Y"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    return None


def build_point_in_time_split(
    raw_rows: Sequence[RawOrderRow],
    dataset_name: str,
    known_modes: Sequence[str],
    quarantine_reasons: Optional[Dict[str, int]] = None,
    dataset_sha256: str = "",
    dataset_file: str = "",
    train_frac: float = 0.60,
    cal_frac: float = 0.20,
) -> TemporalDatasetSplit:
    """Build strictly point-in-time, group-disjoint, label-embargoed train/cal/test splits.

    Factored out so unit tests can invoke the exact production pipeline on synthetic
    multi-line / future-mutation adversarial datasets as well as full DataCo / SCMS CSVs.
    """
    if len(raw_rows) < 20:
        raise ValueError(f"Expected >= 20 valid rows to build temporal split, got {len(raw_rows)}")

    # 1. Group rows by order/PO identifier and sort groups strictly chronologically
    groups_map: Dict[str, List[RawOrderRow]] = defaultdict(list)
    for row in raw_rows:
        groups_map[row.group_id].append(row)

    # Each group's placement timestamp = earliest order_ts across its line items;
    # completion timestamp = latest outcome_ts across its line items.
    ordered_groups: List[Tuple[datetime, str, List[RawOrderRow]]] = []
    for gid, items in groups_map.items():
        items.sort(key=lambda r: (r.order_ts, r.outcome_ts, r.product_category, r.unit_price))
        ordered_groups.append((items[0].order_ts, gid, items))
    ordered_groups.sort(key=lambda g: (g[0], g[1]))

    # 2. Event-driven point-in-time history computation across ordered groups.
    # Min-heap entries: (outcome_ts, group_id, key, is_late_group, mean_delay_group)
    pending_outcomes: List[Tuple[datetime, str, Tuple[str, str], float, float]] = []
    stats_count: Dict[Tuple[str, str], float] = {}
    stats_late_sum: Dict[Tuple[str, str], float] = {}
    stats_delay_sum: Dict[Tuple[str, str], float] = {}

    group_feature_bundles: List[Tuple[datetime, str, List[Tuple[RawOrderRow, OrderFeatureInput]]]] = []

    for group_order_ts, gid, items in ordered_groups:
        # Pop ONLY outcomes strictly completed before this group's earliest order timestamp.
        # Because this group has not been pushed yet, no sibling line item can ever appear here.
        while pending_outcomes and pending_outcomes[0][0] < group_order_ts:
            _, _, key, g_late, g_delay = heapq.heappop(pending_outcomes)
            stats_count[key] = stats_count.get(key, 0.0) + 1.0
            stats_late_sum[key] = stats_late_sum.get(key, 0.0) + g_late
            stats_delay_sum[key] = stats_delay_sum.get(key, 0.0) + g_delay

        encoded_items: List[Tuple[RawOrderRow, OrderFeatureInput]] = []
        # Track distinct (corridor, mode) outcome contributions for this order group
        group_key_delays: Dict[Tuple[str, str], List[float]] = defaultdict(list)
        group_key_lates: Dict[Tuple[str, str], List[int]] = defaultdict(list)
        group_key_max_outcome: Dict[Tuple[str, str], datetime] = {}

        for r in items:
            # Also drain any outcomes strictly earlier than this line item's order_ts
            # (handles rare cases where a PO has multiple line items with slightly different timestamps,
            # while STILL excluding `gid` itself since `gid` is only pushed after the loop!)
            while pending_outcomes and pending_outcomes[0][0] < r.order_ts:
                _, _, key, g_late, g_delay = heapq.heappop(pending_outcomes)
                stats_count[key] = stats_count.get(key, 0.0) + 1.0
                stats_late_sum[key] = stats_late_sum.get(key, 0.0) + g_late
                stats_delay_sum[key] = stats_delay_sum.get(key, 0.0) + g_delay

            key = (r.corridor_region, r.shipping_mode)
            cnt = stats_count.get(key, 0.0)
            pit_late = (stats_late_sum.get(key, 0.0) + PIT_PRIOR_WEIGHT * PIT_PRIOR_LATE_RATE) / (
                cnt + PIT_PRIOR_WEIGHT
            )
            pit_delay = (stats_delay_sum.get(key, 0.0) + PIT_PRIOR_WEIGHT * PIT_PRIOR_MEAN_DELAY) / (
                cnt + PIT_PRIOR_WEIGHT
            )

            inp = OrderFeatureInput(
                scheduled_days=r.scheduled_days,
                shipping_mode=r.shipping_mode,
                corridor_region=r.corridor_region,
                product_category=r.product_category,
                quantity=r.quantity,
                unit_price=r.unit_price,
                order_total=r.order_total,
                order_month=r.order_ts.month,
                order_dow=r.order_ts.weekday(),
                pit_corridor_mode_late_rate=float(pit_late),
                pit_corridor_mode_mean_delay=float(pit_delay),
                pit_corridor_mode_count=float(cnt),
            )
            encoded_items.append((r, inp))
            group_key_delays[key].append(r.delay_days)
            group_key_lates[key].append(r.is_late)
            prev_max = group_key_max_outcome.get(key)
            if prev_max is None or r.outcome_ts > prev_max:
                group_key_max_outcome[key] = r.outcome_ts

        # Push this order group's completed outcome ONCE per (order, corridor, mode) at its completion ts
        for key, dlist in group_key_delays.items():
            mean_d = float(sum(dlist) / len(dlist))
            late_f = 1.0 if any(x > 0 for x in group_key_lates[key]) else 0.0
            heapq.heappush(pending_outcomes, (group_key_max_outcome[key], gid, key, late_f, mean_d))

        group_feature_bundles.append((group_order_ts, gid, encoded_items))

    # 3. Group-disjoint & timestamp-disjoint split boundaries
    total_rows = sum(len(b[2]) for b in group_feature_bundles)
    target_train_rows = int(total_rows * train_frac)
    target_cal_rows = int(total_rows * (train_frac + cal_frac))

    train_bundles: List[Tuple[datetime, str, List[Tuple[RawOrderRow, OrderFeatureInput]]]] = []
    cal_bundles: List[Tuple[datetime, str, List[Tuple[RawOrderRow, OrderFeatureInput]]]] = []
    test_bundles: List[Tuple[datetime, str, List[Tuple[RawOrderRow, OrderFeatureInput]]]] = []

    cum_rows = 0
    n_groups = len(group_feature_bundles)
    idx = 0

    # Fill train split snapping to strict timestamp boundary
    while idx < n_groups - 2:
        b = group_feature_bundles[idx]
        train_bundles.append(b)
        cum_rows += len(b[2])
        idx += 1
        if cum_rows >= target_train_rows:
            # Advance past any groups sharing the exact same order_ts so timestamps never straddle boundary
            last_ts = b[0]
            while idx < n_groups - 2 and group_feature_bundles[idx][0] == last_ts:
                train_bundles.append(group_feature_bundles[idx])
                cum_rows += len(group_feature_bundles[idx][2])
                idx += 1
            break

    # Fill cal split snapping to strict timestamp boundary
    while idx < n_groups - 1:
        b = group_feature_bundles[idx]
        cal_bundles.append(b)
        cum_rows += len(b[2])
        idx += 1
        if cum_rows >= target_cal_rows:
            last_ts = b[0]
            while idx < n_groups - 1 and group_feature_bundles[idx][0] == last_ts:
                cal_bundles.append(group_feature_bundles[idx])
                cum_rows += len(group_feature_bundles[idx][2])
                idx += 1
            break

    test_bundles = group_feature_bundles[idx:]
    if not train_bundles or not cal_bundles or not test_bundles:
        raise ValueError("Unable to form non-empty group-disjoint train/cal/test splits.")

    train_cutoff_ts = cal_bundles[0][0]
    cal_cutoff_ts = test_bundles[0][0]

    # 4. Embargo rows whose outcomes occur at or after the split cutoff (not yet observable at fit time!)
    train_pairs: List[Tuple[RawOrderRow, OrderFeatureInput]] = []
    embargoed_train_rows = 0
    for _, _, items in train_bundles:
        for pair in items:
            if pair[0].outcome_ts < train_cutoff_ts:
                train_pairs.append(pair)
            else:
                embargoed_train_rows += 1

    cal_pairs: List[Tuple[RawOrderRow, OrderFeatureInput]] = []
    embargoed_cal_rows = 0
    for _, _, items in cal_bundles:
        for pair in items:
            if pair[0].outcome_ts < cal_cutoff_ts:
                cal_pairs.append(pair)
            else:
                embargoed_cal_rows += 1

    test_pairs: List[Tuple[RawOrderRow, OrderFeatureInput]] = []
    for _, _, items in test_bundles:
        test_pairs.extend(items)

    if not train_pairs or not cal_pairs or not test_pairs:
        raise ValueError("Embargo left an empty split; dataset time span is too narrow.")

    # 5. Fit FeatureEncoder strictly on non-embargoed training inputs
    train_inputs = [inp for _, inp in train_pairs]
    cal_inputs = [inp for _, inp in cal_pairs]
    test_inputs = [inp for _, inp in test_pairs]

    encoder = FeatureEncoder().fit(train_inputs)
    X_train = encoder.transform_batch(train_inputs)
    X_cal = encoder.transform_batch(cal_inputs)
    X_test = encoder.transform_batch(test_inputs)

    y_delay_train = np.array([r.delay_days for r, _ in train_pairs], dtype=np.float32)
    y_late_train = np.array([r.is_late for r, _ in train_pairs], dtype=np.int32)
    y_delay_cal = np.array([r.delay_days for r, _ in cal_pairs], dtype=np.float32)
    y_late_cal = np.array([r.is_late for r, _ in cal_pairs], dtype=np.int32)
    y_delay_test = np.array([r.delay_days for r, _ in test_pairs], dtype=np.float32)
    y_late_test = np.array([r.is_late for r, _ in test_pairs], dtype=np.int32)

    test_regions = [r.corridor_region for r, _ in test_pairs]
    test_modes = [r.shipping_mode for r, _ in test_pairs]

    # Empirical test-period delay pools by shipping mode (order-deduplicated per group for replay realism)
    mode_delay_lists: Dict[str, List[float]] = {m: [] for m in known_modes}
    seen_emp_group: set[Tuple[str, str]] = set()
    for r, _ in test_pairs:
        gkey = (r.group_id, r.shipping_mode)
        if gkey not in seen_emp_group and r.shipping_mode in mode_delay_lists:
            seen_emp_group.add(gkey)
            mode_delay_lists[r.shipping_mode].append(r.delay_days)
    empirical_by_mode = {
        m: np.array(vals, dtype=np.float64) if vals else np.array([0.0, 1.0, 2.0], dtype=np.float64)
        for m, vals in mode_delay_lists.items()
    }

    distinct_train = len({r.group_id for r, _ in train_pairs})
    distinct_cal = len({r.group_id for r, _ in cal_pairs})
    distinct_test = len({r.group_id for r, _ in test_pairs})

    metadata: Dict[str, Any] = {
        "dataset": dataset_name,
        "dataset_file": dataset_file,
        "dataset_sha256": dataset_sha256,
        "feature_schema": encoder.to_schema_dict(),
        "total_valid_line_items": len(raw_rows),
        "total_valid_orders": len(train_pairs) + len(cal_pairs) + len(test_pairs),
        "total_distinct_orders": distinct_train + distinct_cal + distinct_test,
        "line_items_train": len(train_pairs),
        "line_items_cal": len(cal_pairs),
        "line_items_test": len(test_pairs),
        "train_orders": len(train_pairs),
        "calibration_orders": len(cal_pairs),
        "test_orders": len(test_pairs),
        "distinct_orders_train": distinct_train,
        "distinct_orders_cal": distinct_cal,
        "distinct_orders_test": distinct_test,
        "embargoed_train_rows": embargoed_train_rows,
        "embargoed_cal_rows": embargoed_cal_rows,
        "quarantined_rows": sum((quarantine_reasons or {}).values()),
        "quarantine_reasons": dict(quarantine_reasons or {}),
        "train_cutoff_ts": train_cutoff_ts.isoformat(),
        "cal_cutoff_ts": cal_cutoff_ts.isoformat(),
        "train_date_range": (
            train_pairs[0][0].order_ts.strftime("%Y-%m-%d"),
            train_pairs[-1][0].order_ts.strftime("%Y-%m-%d"),
        ),
        "cal_date_range": (
            cal_pairs[0][0].order_ts.strftime("%Y-%m-%d"),
            cal_pairs[-1][0].order_ts.strftime("%Y-%m-%d"),
        ),
        "test_date_range": (
            test_pairs[0][0].order_ts.strftime("%Y-%m-%d"),
            test_pairs[-1][0].order_ts.strftime("%Y-%m-%d"),
        ),
        "test_late_rate": float(np.mean(y_late_test)),
        "test_mean_delay_days": float(np.mean(y_delay_test)),
        "region_vocab": dict(encoder.corridor_region_vocab),
        "category_vocab": dict(encoder.product_category_vocab),
        "shipping_mode_vocab": dict(encoder.shipping_mode_vocab),
    }

    return TemporalDatasetSplit(
        X_train=X_train,
        y_delay_train=y_delay_train,
        y_late_train=y_late_train,
        X_cal=X_cal,
        y_delay_cal=y_delay_cal,
        y_late_cal=y_late_cal,
        X_test=X_test,
        y_delay_test=y_delay_test,
        y_late_test=y_late_test,
        feature_names=list(FEATURE_NAMES),
        encoder=encoder,
        metadata=metadata,
        empirical_delays_by_mode=empirical_by_mode,
        all_test_regions=test_regions,
        all_test_modes=test_modes,
        train_group_ids=[r.group_id for r, _ in train_pairs],
        cal_group_ids=[r.group_id for r, _ in cal_pairs],
        test_group_ids=[r.group_id for r, _ in test_pairs],
        train_order_ts=[r.order_ts for r, _ in train_pairs],
        train_outcome_ts=[r.outcome_ts for r, _ in train_pairs],
        cal_order_ts=[r.order_ts for r, _ in cal_pairs],
        cal_outcome_ts=[r.outcome_ts for r, _ in cal_pairs],
        test_order_ts=[r.order_ts for r, _ in test_pairs],
        test_outcome_ts=[r.outcome_ts for r, _ in test_pairs],
        train_inputs=train_inputs,
        cal_inputs=cal_inputs,
        test_inputs=test_inputs,
    )


def load_dataco_temporal(
    csv_path: Path | str = DEFAULT_DATACO_PATH,
    max_rows: Optional[int] = None,
) -> TemporalDatasetSplit:
    """Load DataCo Smart Supply Chain CSV with strict point-in-time history, Order-ID grouping, and label embargo."""
    path = Path(csv_path)
    if not path.exists():
        raise FileNotFoundError(
            f"DataCo dataset not found at {path}. "
            "Download DataCoSupplyChainDataset.csv into data/DataCoSupplyChainDataset.csv."
        )

    raw_rows: List[RawOrderRow] = []
    quarantine: Counter[str] = Counter()
    excluded_status = {"CANCELED", "SUSPECTED_FRAUD"}

    with open(path, "r", encoding="latin-1", newline="") as f:
        reader = csv.DictReader(f)
        for row_num, row in enumerate(reader, start=2):
            status = (row.get("Order Status") or "").strip().upper()
            if status in excluded_status:
                quarantine[f"excluded_status_{status.lower()}"] += 1
                continue

            order_dt = _parse_dataco_date(row.get("order date (DateOrders)", ""))
            ship_dt = _parse_dataco_date(row.get("shipping date (DateOrders)", ""))
            if order_dt is None:
                quarantine["invalid_order_date"] += 1
                continue
            if ship_dt is None:
                quarantine["invalid_shipping_date"] += 1
                continue
            if ship_dt < order_dt:
                quarantine["shipping_before_order"] += 1
                continue

            try:
                real_days = float(row["Days for shipping (real)"])
                sched_days = float(row["Days for shipment (scheduled)"])
                qty = float(row["Order Item Quantity"])
                price = float(row["Order Item Product Price"])
                sales = float(row["Sales"])
            except (KeyError, ValueError):
                quarantine["invalid_numeric_fields"] += 1
                continue

            order_id = (row.get("Order Id") or "").strip() or f"ROW-{row_num}"
            delay_days = real_days - sched_days
            raw_rows.append(
                RawOrderRow(
                    group_id=order_id,
                    order_ts=order_dt,
                    outcome_ts=ship_dt,
                    scheduled_days=sched_days,
                    delay_days=delay_days,
                    is_late=1 if delay_days > 0 else 0,
                    shipping_mode=(row.get("Shipping Mode") or "Standard Class").strip() or "Standard Class",
                    corridor_region=(row.get("Order Region") or "Unknown").strip() or "Unknown",
                    product_category=(row.get("Category Name") or "Unknown").strip() or "Unknown",
                    quantity=max(qty, 0.0),
                    unit_price=max(price, 0.01),
                    order_total=max(sales, 0.01),
                )
            )

    if max_rows is not None and len(raw_rows) > max_rows:
        raw_rows.sort(key=lambda r: (r.order_ts, r.group_id))
        raw_rows = raw_rows[-max_rows:]

    return build_point_in_time_split(
        raw_rows=raw_rows,
        dataset_name="DataCo Smart Supply Chain (Constante et al., 2019)",
        known_modes=SHIPPING_MODES,
        quarantine_reasons=dict(quarantine),
        dataset_sha256=file_sha256(path),
        dataset_file=path.name,
    )


def load_scms_temporal(
    csv_path: Path | str = DEFAULT_SCMS_PATH,
) -> TemporalDatasetSplit:
    """Load real USAID SCMS B2B international procurement POs using strictly observable timestamps.

    Prediction timestamp: `PO Sent to Vendor Date` (rows without a valid PO creation date, such as
        `N/A - From RDC` regional stock draws or `Date Not Captured`, are explicitly quarantined).
    Outcome availability timestamp: `Delivered to Client Date` (rows with inverted delivery < PO
        creation or missing scheduled/delivered dates are quarantined).
    Grouping: `PO / SO #` so multi-line POs never leak across lines or split boundaries.
    """
    path = Path(csv_path)
    if not path.exists():
        raise FileNotFoundError(f"SCMS dataset not found at {path}.")

    raw_rows: List[RawOrderRow] = []
    quarantine: Counter[str] = Counter()

    with open(path, "r", encoding="utf-8-sig", errors="replace", newline="") as f:
        reader = csv.DictReader(f)
        for row_num, row in enumerate(reader, start=2):
            raw_po_dt = (row.get("PO Sent to Vendor Date") or "").strip()
            po_dt = _parse_scms_date(raw_po_dt)
            if po_dt is None:
                low = raw_po_dt.lower()
                if "rdc" in low:
                    quarantine["rdc_stock_draw_no_vendor_po_date"] += 1
                elif "not captured" in low or not raw_po_dt:
                    quarantine["missing_po_sent_date"] += 1
                else:
                    quarantine["unparseable_po_sent_date"] += 1
                continue

            sched_dt = _parse_scms_date(row.get("Scheduled Delivery Date", ""))
            deliv_dt = _parse_scms_date(row.get("Delivered to Client Date", ""))
            if sched_dt is None:
                quarantine["missing_scheduled_delivery_date"] += 1
                continue
            if deliv_dt is None:
                quarantine["missing_delivered_date"] += 1
                continue
            if deliv_dt < po_dt:
                quarantine["delivered_before_po_sent"] += 1
                continue

            sched_lead = float(max(1, min(365, (sched_dt - po_dt).days)))
            delay_days = float(np.clip((deliv_dt - sched_dt).days, -60, 180))

            try:
                qty = float(row.get("Line Item Quantity") or 1.0)
                val = float(row.get("Line Item Value") or 100.0)
                unit_p = float(row.get("Unit Price") or 1.0)
            except ValueError:
                quarantine["invalid_numeric_fields"] += 1
                continue

            po_id = (row.get("PO / SO #") or "").strip() or f"SCMS-ROW-{row_num}"
            raw_rows.append(
                RawOrderRow(
                    group_id=po_id,
                    order_ts=po_dt,
                    outcome_ts=deliv_dt,
                    scheduled_days=sched_lead,
                    delay_days=delay_days,
                    is_late=1 if delay_days > 0 else 0,
                    shipping_mode=(row.get("Shipment Mode") or "Air").strip() or "Air",
                    corridor_region=(row.get("Country") or "Unknown").strip() or "Unknown",
                    product_category=(row.get("Product Group") or "ARV").strip() or "ARV",
                    quantity=max(qty, 1.0),
                    unit_price=max(unit_p, 0.01),
                    order_total=max(val, 1.0),
                )
            )

    return build_point_in_time_split(
        raw_rows=raw_rows,
        dataset_name="USAID SCMS B2B Procurement Delivery History (Vendor POs with observable PO Sent Date)",
        known_modes=SCMS_MODES,
        quarantine_reasons=dict(quarantine),
        dataset_sha256=file_sha256(path),
        dataset_file=path.name,
    )
