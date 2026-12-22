"""Real-world supply-chain dataset loader (DataCo Smart Supply Chain, 180,519 orders).

Citation:
    Constante, Fabian; Silva, Fernando; Pereira, António (2019),
    "DataCo SMART SUPPLY CHAIN FOR BIG DATA ANALYSIS", Mendeley Data.

Leakage guarantees:
    1. Strictly chronological train (60%) / conformal-calibration (20%) / out-of-time test (20%) split.
    2. Excludes post-order outcome columns (Delivery Status, shipping date, Late_delivery_risk)
       from input features.
    3. Drops CANCELED and SUSPECTED_FRAUD orders so non-deliveries do not corrupt delay distributions.
"""

from __future__ import annotations

import csv
import math
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Tuple

import numpy as np

DEFAULT_DATACO_PATH = Path(__file__).resolve().parent.parent / "data" / "DataCoSupplyChainDataset.csv"

SHIPPING_MODES = ("Same Day", "First Class", "Second Class", "Standard Class")
MARKETS = ("Africa", "Europe", "LATAM", "Pacific Asia", "USCA")
SEGMENTS = ("Consumer", "Corporate", "Home Office")
PAYMENT_TYPES = ("DEBIT", "TRANSFER", "PAYMENT", "CASH")

FEATURE_NAMES = [
    "scheduled_days",
    "shipping_mode_idx",
    "market_idx",
    "region_idx",
    "category_idx",
    "segment_idx",
    "payment_idx",
    "quantity",
    "unit_price_log",
    "order_total_log",
    "order_month",
    "order_dow",
    "order_hour",
    "causal_region_mode_late_rate",
    "causal_region_mode_mean_delay",
]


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
    metadata: Dict[str, object]
    # Real empirical delay pools by shipping mode (for realistic 365-day replay!)
    empirical_delays_by_mode: Dict[str, np.ndarray]
    all_test_regions: List[str]
    all_test_modes: List[str]


def _parse_date(raw: str) -> datetime:
    for fmt in ("%m/%d/%Y %H:%M", "%Y-%m-%d %H:%M:%S", "%m/%d/%Y"):
        try:
            return datetime.strptime(raw.strip(), fmt)
        except ValueError:
            continue
    return datetime(2016, 1, 1)


def load_dataco_temporal(
    csv_path: Path | str = DEFAULT_DATACO_PATH,
    max_rows: int | None = None,
) -> TemporalDatasetSplit:
    """Load DataCo Smart Supply Chain CSV with strict chronological ordering and zero leakage."""
    path = Path(csv_path)
    if not path.exists():
        raise FileNotFoundError(
            f"DataCo dataset not found at {path}. "
            "Download DataCoSupplyChainDataset.csv into data/DataCoSupplyChainDataset.csv."
        )

    rows: List[Tuple[datetime, dict]] = []
    excluded_status = {"CANCELED", "SUSPECTED_FRAUD"}

    with open(path, "r", encoding="latin-1", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            if row.get("Order Status", "").strip().upper() in excluded_status:
                continue
            try:
                real_days = float(row["Days for shipping (real)"])
                sched_days = float(row["Days for shipment (scheduled)"])
                qty = float(row["Order Item Quantity"])
                price = float(row["Order Item Product Price"])
                sales = float(row["Sales"])
            except (KeyError, ValueError):
                continue

            dt = _parse_date(row.get("order date (DateOrders)", ""))
            rows.append((dt, {
                "real_days": real_days,
                "sched_days": sched_days,
                "delay_days": real_days - sched_days,
                "is_late": 1 if (real_days - sched_days) > 0 else 0,
                "mode": row.get("Shipping Mode", "Standard Class").strip(),
                "market": row.get("Market", "USCA").strip(),
                "region": row.get("Order Region", "Unknown").strip(),
                "category": row.get("Category Name", "Unknown").strip(),
                "segment": row.get("Customer Segment", "Consumer").strip(),
                "payment": row.get("Type", "DEBIT").strip(),
                "qty": qty,
                "price": max(price, 0.01),
                "sales": max(sales, 0.01),
                "dt": dt,
            }))

    # Strict chronological sort BEFORE feature encoding or splitting
    rows.sort(key=lambda pair: pair[0])
    if max_rows is not None and len(rows) > max_rows:
        rows = rows[-max_rows:]

    n = len(rows)
    if n < 100:
        raise ValueError(f"Expected >= 100 valid DataCo rows, got {n}")

    train_end = int(n * 0.60)
    cal_end = int(n * 0.80)

    # Fit categorical vocabularies strictly on training split
    region_vocab: Dict[str, int] = {}
    cat_vocab: Dict[str, int] = {}
    for _, r in rows[:train_end]:
        if r["region"] not in region_vocab:
            region_vocab[r["region"]] = len(region_vocab)
        if r["category"] not in cat_vocab:
            cat_vocab[r["category"]] = len(cat_vocab)

    mode_map = {m: i for i, m in enumerate(SHIPPING_MODES)}
    market_map = {m: i for i, m in enumerate(MARKETS)}
    seg_map = {s: i for i, s in enumerate(SEGMENTS)}
    pay_map = {p: i for i, p in enumerate(PAYMENT_TYPES)}

    # Strictly causal expanding-window stats per (region, shipping_mode)
    # Every row only sees outcomes from STRICTLY EARLIER orders.
    prior_late = 0.50
    prior_delay = 0.50
    prior_weight = 10.0
    stats_count: Dict[Tuple[str, str], float] = {}
    stats_late_sum: Dict[Tuple[str, str], float] = {}
    stats_delay_sum: Dict[Tuple[str, str], float] = {}

    X = np.zeros((n, len(FEATURE_NAMES)), dtype=np.float32)
    y_delay = np.zeros(n, dtype=np.float32)
    y_late = np.zeros(n, dtype=np.int32)
    test_regions: List[str] = []
    test_modes: List[str] = []
    mode_delay_lists: Dict[str, List[float]] = {m: [] for m in SHIPPING_MODES}

    for i, (dt, r) in enumerate(rows):
        key = (r["region"], r["mode"])
        cnt = stats_count.get(key, 0.0)
        c_late = (stats_late_sum.get(key, 0.0) + prior_weight * prior_late) / (cnt + prior_weight)
        c_delay = (stats_delay_sum.get(key, 0.0) + prior_weight * prior_delay) / (cnt + prior_weight)

        X[i, 0] = r["sched_days"]
        X[i, 1] = mode_map.get(r["mode"], 3)
        X[i, 2] = market_map.get(r["market"], 0)
        X[i, 3] = region_vocab.get(r["region"], len(region_vocab))
        X[i, 4] = cat_vocab.get(r["category"], len(cat_vocab))
        X[i, 5] = seg_map.get(r["segment"], 0)
        X[i, 6] = pay_map.get(r["payment"], 0)
        X[i, 7] = r["qty"]
        X[i, 8] = math.log1p(r["price"])
        X[i, 9] = math.log1p(r["sales"])
        X[i, 10] = dt.month
        X[i, 11] = dt.weekday()
        X[i, 12] = dt.hour
        X[i, 13] = c_late
        X[i, 14] = c_delay

        y_delay[i] = r["delay_days"]
        y_late[i] = r["is_late"]

        # Update causal statistics AFTER encoding row i
        stats_count[key] = cnt + 1.0
        stats_late_sum[key] = stats_late_sum.get(key, 0.0) + r["is_late"]
        stats_delay_sum[key] = stats_delay_sum.get(key, 0.0) + r["delay_days"]

        if i >= cal_end:
            test_regions.append(r["region"])
            test_modes.append(r["mode"])
            if r["mode"] in mode_delay_lists:
                mode_delay_lists[r["mode"]].append(r["delay_days"])

    empirical_by_mode = {
        m: np.array(vals, dtype=np.float64) if vals else np.array([0.0, 1.0, 2.0], dtype=np.float64)
        for m, vals in mode_delay_lists.items()
    }

    metadata = {
        "dataset": "DataCo Smart Supply Chain (Constante et al., 2019)",
        "total_valid_orders": n,
        "train_orders": train_end,
        "calibration_orders": cal_end - train_end,
        "test_orders": n - cal_end,
        "train_date_range": (rows[0][0].strftime("%Y-%m-%d"), rows[train_end - 1][0].strftime("%Y-%m-%d")),
        "cal_date_range": (rows[train_end][0].strftime("%Y-%m-%d"), rows[cal_end - 1][0].strftime("%Y-%m-%d")),
        "test_date_range": (rows[cal_end][0].strftime("%Y-%m-%d"), rows[-1][0].strftime("%Y-%m-%d")),
        "test_late_rate": float(np.mean(y_late[cal_end:])),
        "test_mean_delay_days": float(np.mean(y_delay[cal_end:])),
        "region_vocab": region_vocab,
        "category_vocab": cat_vocab,
    }

    return TemporalDatasetSplit(
        X_train=X[:train_end],
        y_delay_train=y_delay[:train_end],
        y_late_train=y_late[:train_end],
        X_cal=X[train_end:cal_end],
        y_delay_cal=y_delay[train_end:cal_end],
        y_late_cal=y_late[train_end:cal_end],
        X_test=X[cal_end:],
        y_delay_test=y_delay[cal_end:],
        y_late_test=y_late[cal_end:],
        feature_names=list(FEATURE_NAMES),
        metadata=metadata,
        empirical_delays_by_mode=empirical_by_mode,
        all_test_regions=test_regions,
        all_test_modes=test_modes,
    )


DEFAULT_SCMS_PATH = Path(__file__).resolve().parent.parent / "data" / "SCMS_Delivery_History_Dataset.csv"
SCMS_MODES = ("Air", "Air Charter", "Truck", "Ocean")


def _parse_scms_date(raw: str) -> datetime | None:
    s = (raw or "").strip()
    if not s or "not" in s.lower() or "pre-" in s.lower() or "n/a" in s.lower():
        return None
    for fmt in ("%d-%b-%y", "%m/%d/%y", "%Y-%m-%d", "%d-%b-%Y"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    return None


def load_scms_temporal(
    csv_path: Path | str = DEFAULT_SCMS_PATH,
) -> TemporalDatasetSplit:
    """Load real USAID SCMS B2B international procurement shipments (10,324 POs, 43 countries).

    Complements DataCo (0-6d commercial shipping) with real multi-week B2B vendor POs
    across Air, Ocean, Truck, and Air Charter corridors. Strictly chronological 60/20/20 split.
    """
    path = Path(csv_path)
    if not path.exists():
        raise FileNotFoundError(f"SCMS dataset not found at {path}.")

    rows: List[Tuple[datetime, dict]] = []
    with open(path, "r", encoding="utf-8-sig", errors="replace", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            sched_dt = _parse_scms_date(row.get("Scheduled Delivery Date", ""))
            deliv_dt = _parse_scms_date(row.get("Delivered to Client Date", ""))
            if not sched_dt or not deliv_dt:
                continue
            po_dt = _parse_scms_date(row.get("PO Sent to Vendor Date", ""))
            sched_lead = float(max(1, min(365, (sched_dt - po_dt).days))) if (po_dt and sched_dt > po_dt) else 45.0
            delay_days = float(np.clip((deliv_dt - sched_dt).days, -60, 180))
            try:
                qty = float(row.get("Line Item Quantity") or 1.0)
                val = float(row.get("Line Item Value") or 100.0)
                unit_p = float(row.get("Unit Price") or 1.0)
            except ValueError:
                qty, val, unit_p = 1.0, 100.0, 1.0

            rows.append((sched_dt, {
                "sched_days": sched_lead,
                "delay_days": delay_days,
                "is_late": 1 if delay_days > 0 else 0,
                "mode": (row.get("Shipment Mode") or "Air").strip() or "Air",
                "country": (row.get("Country") or "Unknown").strip(),
                "vendor": (row.get("Vendor") or "Unknown").strip(),
                "fulfill": (row.get("Fulfill Via") or "Direct Drop").strip(),
                "inco": (row.get("Vendor INCO Term") or "EXW").strip(),
                "prod_group": (row.get("Product Group") or "ARV").strip(),
                "qty": max(qty, 1.0),
                "unit_p": max(unit_p, 0.01),
                "val": max(val, 1.0),
                "dt": sched_dt,
            }))

    rows.sort(key=lambda p: p[0])
    n = len(rows)
    train_end = int(n * 0.60)
    cal_end = int(n * 0.80)

    country_vocab: Dict[str, int] = {}
    vendor_vocab: Dict[str, int] = {}
    inco_vocab: Dict[str, int] = {}
    pg_vocab: Dict[str, int] = {}
    for _, r in rows[:train_end]:
        country_vocab.setdefault(r["country"], len(country_vocab))
        vendor_vocab.setdefault(r["vendor"], len(vendor_vocab))
        inco_vocab.setdefault(r["inco"], len(inco_vocab))
        pg_vocab.setdefault(r["prod_group"], len(pg_vocab))

    mode_map = {m: i for i, m in enumerate(SCMS_MODES)}
    stats_cnt: Dict[Tuple[str, str], float] = {}
    stats_late: Dict[Tuple[str, str], float] = {}
    stats_delay: Dict[Tuple[str, str], float] = {}

    X = np.zeros((n, len(FEATURE_NAMES)), dtype=np.float32)
    y_delay = np.zeros(n, dtype=np.float32)
    y_late = np.zeros(n, dtype=np.int32)
    test_regions: List[str] = []
    test_modes: List[str] = []
    mode_delays: Dict[str, List[float]] = {m: [] for m in SCMS_MODES}

    for i, (dt, r) in enumerate(rows):
        key = (r["vendor"], r["mode"])
        cnt = stats_cnt.get(key, 0.0)
        c_late = (stats_late.get(key, 0.0) + 5.0 * 0.15) / (cnt + 5.0)
        c_delay = (stats_delay.get(key, 0.0) + 5.0 * 0.0) / (cnt + 5.0)

        X[i, 0] = r["sched_days"]
        X[i, 1] = mode_map.get(r["mode"], 0)
        X[i, 2] = 1.0 if r["fulfill"] == "Direct Drop" else 0.0
        X[i, 3] = country_vocab.get(r["country"], len(country_vocab))
        X[i, 4] = vendor_vocab.get(r["vendor"], len(vendor_vocab))
        X[i, 5] = inco_vocab.get(r["inco"], len(inco_vocab))
        X[i, 6] = pg_vocab.get(r["prod_group"], len(pg_vocab))
        X[i, 7] = math.log1p(r["qty"])
        X[i, 8] = math.log1p(r["unit_p"])
        X[i, 9] = math.log1p(r["val"])
        X[i, 10] = dt.month
        X[i, 11] = dt.weekday()
        X[i, 12] = 0.0
        X[i, 13] = c_late
        X[i, 14] = c_delay

        y_delay[i] = r["delay_days"]
        y_late[i] = r["is_late"]

        stats_cnt[key] = cnt + 1.0
        stats_late[key] = stats_late.get(key, 0.0) + r["is_late"]
        stats_delay[key] = stats_delay.get(key, 0.0) + r["delay_days"]

        if i >= cal_end:
            test_regions.append(r["country"])
            test_modes.append(r["mode"])
            if r["mode"] in mode_delays:
                mode_delays[r["mode"]].append(r["delay_days"])

    empirical_by_mode = {
        m: np.array(vals, dtype=np.float64) if vals else np.array([0.0, 3.0, 10.0], dtype=np.float64)
        for m, vals in mode_delays.items()
    }

    metadata = {
        "dataset": "USAID SCMS B2B Procurement Delivery History (10,324 international POs)",
        "total_valid_orders": n,
        "train_orders": train_end,
        "calibration_orders": cal_end - train_end,
        "test_orders": n - cal_end,
        "train_date_range": (rows[0][0].strftime("%Y-%m-%d"), rows[train_end - 1][0].strftime("%Y-%m-%d")),
        "cal_date_range": (rows[train_end][0].strftime("%Y-%m-%d"), rows[cal_end - 1][0].strftime("%Y-%m-%d")),
        "test_date_range": (rows[cal_end][0].strftime("%Y-%m-%d"), rows[-1][0].strftime("%Y-%m-%d")),
        "test_late_rate": float(np.mean(y_late[cal_end:])),
        "test_mean_delay_days": float(np.mean(y_delay[cal_end:])),
        "region_vocab": country_vocab,
        "category_vocab": vendor_vocab,
    }

    return TemporalDatasetSplit(
        X_train=X[:train_end],
        y_delay_train=y_delay[:train_end],
        y_late_train=y_late[:train_end],
        X_cal=X[train_end:cal_end],
        y_delay_cal=y_delay[train_end:cal_end],
        y_late_cal=y_late[train_end:cal_end],
        X_test=X[cal_end:],
        y_delay_test=y_delay[cal_end:],
        y_late_test=y_late[cal_end:],
        feature_names=list(FEATURE_NAMES),
        metadata=metadata,
        empirical_delays_by_mode=empirical_by_mode,
        all_test_regions=test_regions,
        all_test_modes=test_modes,
    )

