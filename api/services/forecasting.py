"""Offline-artifact forecaster loader & point-in-time live feature builder.

Guarantees:
    - Never retrains ML models inside a live HTTP request.
    - Builds the exact typed OrderFeatureInput used during offline training, computing
      point-in-time (corridor_region, shipping_mode) history strictly from completed
      receipts with received_at < as_of_ts (never including outstanding orders).
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
from typing import Dict, List, Optional

from sqlalchemy.orm import Session

from leadlock.features import OrderFeatureInput, compute_pit_history_stats
from leadlock.forecast import ARTIFACT_PATH, ConformalDelayForecaster, DelayPrediction, OnlineACIState

from ..models import PurchaseOrderRecord, ReceiptRecord, SKURecord, SupplierRecord

_FORECASTER: Optional[ConformalDelayForecaster] = None


def get_forecaster() -> ConformalDelayForecaster:
    """Load pre-trained versioned model artifact (never retrains inside a request)."""
    global _FORECASTER
    if _FORECASTER is None:
        _FORECASTER = ConformalDelayForecaster.load(ARTIFACT_PATH)
    return _FORECASTER


def set_forecaster_for_tests(forecaster: Optional[ConformalDelayForecaster]) -> None:
    global _FORECASTER
    _FORECASTER = forecaster


def build_live_order_feature_input(
    db: Session,
    tenant_id: str,
    po: PurchaseOrderRecord,
    sku: Optional[SKURecord],
    sup: Optional[SupplierRecord],
    as_of_ts: Optional[datetime] = None,
) -> OrderFeatureInput:
    """Construct the exact typed OrderFeatureInput from live workspace tables at timestamp `as_of_ts`."""
    ref_ts = as_of_ts or po.order_placed_at or po.created_at or datetime.now(timezone.utc)
    if ref_ts.tzinfo is None:
        ref_ts = ref_ts.replace(tzinfo=timezone.utc)

    corridor_region = (sup.country if sup and sup.country else "Unknown").strip()
    shipping_mode = (po.shipping_mode or "Standard Class").strip()
    product_category = (sku.category if sku and sku.category else "General").strip()

    # Query strictly completed prior receipts strictly BEFORE ref_ts for matching (corridor_region, shipping_mode)
    # Exclude receipts belonging to the current PO itself.
    prior_receipts = (
        db.query(ReceiptRecord)
        .filter(
            ReceiptRecord.tenant_id == tenant_id,
            ReceiptRecord.po_number != po.po_number,
        )
        .order_by(ReceiptRecord.received_at.asc(), ReceiptRecord.id.asc())
        .all()
    )

    sup_country_map: Dict[str, str] = {
        s.supplier_code: (s.country or "Unknown").strip()
        for s in db.query(SupplierRecord).filter_by(tenant_id=tenant_id).all()
    }
    po_mode_map: Dict[str, str] = {
        p.po_number: (p.shipping_mode or "Standard Class").strip()
        for p in db.query(PurchaseOrderRecord).filter_by(tenant_id=tenant_id).all()
    }

    # Aggregate strictly completed prior receipts per PO (only receipts completed strictly before ref_ts)
    po_buckets: Dict[str, List[ReceiptRecord]] = defaultdict(list)
    for rec in prior_receipts:
        rec_ts = rec.received_at or rec.recorded_at
        if rec_ts is None:
            continue
        if rec_ts.tzinfo is None:
            rec_ts = rec_ts.replace(tzinfo=timezone.utc)
        if rec_ts >= ref_ts:
            continue
        rec_region = sup_country_map.get(rec.supplier_code, "Unknown")
        rec_mode = po_mode_map.get(rec.po_number, "Standard Class")
        if rec_region == corridor_region and rec_mode == shipping_mode:
            po_buckets[rec.po_number].append(rec)

    completed_po_delays: List[float] = []
    for recs in po_buckets.values():
        total_q = sum(max(1, int(r.quantity_received)) for r in recs)
        w_delay = (
            sum(max(1, int(r.quantity_received)) * float(r.actual_lead_days - r.promised_lead_days) for r in recs)
            / float(total_q)
        )
        completed_po_delays.append(w_delay)

    pit_late, pit_delay, pit_cnt = compute_pit_history_stats(completed_po_delays)

    placed_ts = po.order_placed_at or po.created_at or ref_ts
    return OrderFeatureInput(
        scheduled_days=float(po.scheduled_days),
        shipping_mode=shipping_mode,
        corridor_region=corridor_region,
        product_category=product_category,
        quantity=float(po.quantity),
        unit_price=float(po.unit_price),
        order_total=float(po.quantity) * float(po.unit_price),
        order_month=int(placed_ts.month),
        order_dow=int(placed_ts.weekday()),
        pit_corridor_mode_late_rate=pit_late,
        pit_corridor_mode_mean_delay=pit_delay,
        pit_corridor_mode_count=pit_cnt,
    )


def score_and_persist_po_forecast(
    db: Session,
    tenant_id: str,
    po: PurchaseOrderRecord,
    sku: Optional[SKURecord],
    sup: Optional[SupplierRecord],
    as_of_ts: Optional[datetime] = None,
) -> tuple[DelayPrediction, OrderFeatureInput]:
    """Run unified forecaster on live PO features and persist exact q90, margin, bound, and model version."""
    forecaster = get_forecaster()
    aci_state = OnlineACIState(alpha_t=sup.aci_alpha_t if sup else 0.10)
    if sup and sup.aci_residuals:
        aci_state.residuals.extend(sup.aci_residuals[-80:])
    else:
        aci_state.seed_residuals(forecaster.cal_residuals_sample)

    feat = build_live_order_feature_input(db, tenant_id, po, sku, sup, as_of_ts=as_of_ts)
    now_utc = as_of_ts or datetime.now(timezone.utc)
    pred = forecaster.predict_order(feature_input=feat, aci_state=aci_state, predicted_at=now_utc)

    # Persist exact placement/scoring prediction metadata on the PO for exact delayed-feedback ACI updates
    po.predicted_raw_q90_delay = pred.raw_q90_delay_days
    po.predicted_conformal_margin = pred.conformal_margin_days
    po.predicted_p90_bound = pred.p90_upper_conformal_days
    po.conformal_p90_delay = pred.p90_upper_conformal_days
    po.late_probability = pred.late_probability
    po.forecast_model_version = pred.model_version
    po.forecast_schema_version = pred.feature_schema_version
    po.forecast_predicted_at = now_utc

    return pred, feat
