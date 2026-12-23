"""Offline-artifact forecaster loader, completed-PO PIT feature builder, & versioned PO forecasts.

Guarantees:
    - Never retrains ML models inside a live HTTP request.
    - Builds the exact typed OrderFeatureInput used during offline training, computing
      point-in-time (corridor_region, shipping_mode) history strictly from FULLY COMPLETED
      prior POs visible strictly before `as_of_ts` (incomplete partial receipts are excluded).
    - Freezes the original order-time forecast (`predicted_raw_q90_delay`, `predicted_conformal_margin`,
      `predicted_p90_bound`) for delayed-label Online ACI updates; subsequent supplier-email
      rescores are appended as separate versions in `ll_po_forecast_versions` without overwriting
      the frozen order-time ACI baseline.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
from typing import Dict, List, Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from leadlock.features import OrderFeatureInput, compute_pit_history_stats
from leadlock.forecast import ARTIFACT_PATH, ConformalDelayForecaster, DelayPrediction, OnlineACIState

from ..models import POForecastVersionRecord, PurchaseOrderRecord, ReceiptRecord, SKURecord, SupplierRecord

_FORECASTER: Optional[ConformalDelayForecaster] = None


def _norm_utc(ts: Optional[datetime]) -> Optional[datetime]:
    if ts is None:
        return None
    return ts if ts.tzinfo is not None else ts.replace(tzinfo=timezone.utc)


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
    """Construct the exact typed OrderFeatureInput from live workspace tables at timestamp `as_of_ts`.

    Matches offline semantics:
      - Groups receipts by prior PO (`po_number != po.po_number`).
      - Includes a prior PO ONLY if it was fully completed strictly before `as_of_ts`
        (received_qty before `as_of_ts` >= ordered quantity, or explicitly finalized
        `completed_at < as_of_ts`). Incomplete/partial prior POs are strictly excluded.
      - Computes quantity-weighted PO delay per completed PO and counts 1 completed PO = 1 observation.
      - Normalizes missing region/category/mode identically to offline training (`"Unknown"` / `"Standard Class"`).
    """
    ref_ts = _norm_utc(as_of_ts or po.order_placed_at or po.created_at) or datetime.now(timezone.utc)

    corridor_region = (sup.country if sup and sup.country else "Unknown").strip() or "Unknown"
    shipping_mode = (po.shipping_mode or "Standard Class").strip() or "Standard Class"
    product_category = (sku.category if sku and sku.category else "Unknown").strip() or "Unknown"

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
        s.supplier_code: ((s.country or "Unknown").strip() or "Unknown")
        for s in db.query(SupplierRecord).filter_by(tenant_id=tenant_id).all()
    }
    po_map: Dict[str, PurchaseOrderRecord] = {
        p.po_number: p
        for p in db.query(PurchaseOrderRecord).filter_by(tenant_id=tenant_id).all()
    }

    # Group receipts strictly BEFORE ref_ts by prior PO
    po_buckets_before_ref: Dict[str, List[ReceiptRecord]] = defaultdict(list)
    for rec in prior_receipts:
        rec_ts = _norm_utc(rec.received_at or rec.recorded_at)
        if rec_ts is None or rec_ts >= ref_ts:
            continue
        rec_region = sup_country_map.get(rec.supplier_code, "Unknown")
        prior_po = po_map.get(rec.po_number)
        rec_mode = ((prior_po.shipping_mode if prior_po else "Standard Class") or "Standard Class").strip() or "Standard Class"
        if rec_region == corridor_region and rec_mode == shipping_mode:
            po_buckets_before_ref[rec.po_number].append(rec)

    completed_po_delays: List[float] = []
    for po_num, recs in po_buckets_before_ref.items():
        prior_po = po_map.get(po_num)
        total_q_before = sum(max(1, int(r.quantity_received)) for r in recs)

        if prior_po is not None:
            completed_ts = _norm_utc(prior_po.completed_at)
            is_fully_completed_before_ref = (
                total_q_before >= int(prior_po.quantity)
                or (completed_ts is not None and completed_ts < ref_ts)
            )
            if not is_fully_completed_before_ref:
                # Incomplete / partial PO as of `ref_ts` — MUST NOT leak into completed history!
                continue

        w_delay = (
            sum(max(1, int(r.quantity_received)) * float(r.actual_lead_days - r.promised_lead_days) for r in recs)
            / float(total_q_before)
        )
        completed_po_delays.append(w_delay)

    pit_late, pit_delay, pit_cnt = compute_pit_history_stats(completed_po_delays)

    placed_ts = _norm_utc(po.order_placed_at or po.created_at) or ref_ts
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
    source: str = "order_placement",
) -> tuple[DelayPrediction, OrderFeatureInput]:
    """Score a PO with the unified forecaster and version the prediction cleanly.

    - The FIRST forecast on a PO (`po.predicted_p90_bound is None`) is frozen as the
      immutable order-time baseline used when Online ACI observes the actual receipt.
    - Subsequent rescores (e.g. `source="supplier_email_rescore"`) append a new versioned
      row in `ll_po_forecast_versions` without overwriting the frozen order-time ACI fields.
    """
    forecaster = get_forecaster()
    aci_state = OnlineACIState(alpha_t=sup.aci_alpha_t if sup else 0.10)
    if sup and sup.aci_residuals:
        aci_state.residuals.extend(sup.aci_residuals[-80:])
    else:
        aci_state.seed_residuals(forecaster.cal_residuals_sample)

    now_utc = _norm_utc(as_of_ts) or datetime.now(timezone.utc)
    feat = build_live_order_feature_input(db, tenant_id, po, sku, sup, as_of_ts=now_utc)
    pred = forecaster.predict_order(feature_input=feat, aci_state=aci_state, predicted_at=now_utc)

    max_ver = (
        db.query(func.max(POForecastVersionRecord.version))
        .filter_by(tenant_id=tenant_id, po_number=po.po_number)
        .scalar()
        or 0
    )
    next_ver = int(max_ver) + 1
    freeze_now = po.predicted_p90_bound is None

    if freeze_now:
        # Freeze original order-time prediction permanently for delayed-label Online ACI
        po.predicted_raw_q90_delay = pred.raw_q90_delay_days
        po.predicted_conformal_margin = pred.conformal_margin_days
        po.predicted_p90_bound = pred.p90_upper_conformal_days
        po.forecast_model_version = pred.model_version
        po.forecast_schema_version = pred.feature_schema_version
        po.forecast_predicted_at = now_utc

    # Latest operational display fields may reflect newest rescore without mutating frozen ACI baseline
    po.conformal_p90_delay = pred.p90_upper_conformal_days
    po.late_probability = pred.late_probability

    db.add(
        POForecastVersionRecord(
            tenant_id=tenant_id,
            po_number=po.po_number,
            version=next_ver,
            source=source,
            is_aci_baseline_frozen=freeze_now,
            raw_q90_delay=pred.raw_q90_delay_days,
            conformal_margin=pred.conformal_margin_days,
            p90_bound=pred.p90_upper_conformal_days,
            late_probability=pred.late_probability,
            model_version=pred.model_version,
            feature_schema_version=pred.feature_schema_version,
            predicted_at=now_utc,
        )
    )
    return pred, feat
