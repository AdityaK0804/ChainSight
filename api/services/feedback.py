"""Closed-Loop Receipt Feedback Service (Idempotent, Partial-Receipt Aggregated, Timestamp-Ordered).

Correctness guarantees:
    1. Idempotent by `(tenant_id, receipt_idempotency_key)` — duplicate receipts NEVER double-add
       received_quantity or double-update ACI, CUSUM, or LinUCB bandit.
    2. Partial receipts are persisted individually and aggregated per PO (`quantity`-weighted
       actual lead time and summed realized stockout cost). ACI, CUSUM, and LinUCB update
       strictly ONCE per PO upon completion (`received_quantity >= quantity` or `is_final_receipt`).
    3. Online ACI uses the exact persisted `predicted_raw_q90_delay` and `predicted_p90_bound`
       captured when the PO was forecasted (NEVER `conformal_p90_delay - 1.0`).
    4. Page's CUSUM is recomputed over completed PO-level delays strictly ordered by completion
       event timestamp (`received_at`, tie-broken by `id`), preventing out-of-order corruption.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from dataclasses import asdict
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from leadlock.drift import detect_supplier_cusum_drift
from leadlock.forecast import OnlineACIState

from ..models import (
    DecisionProposalRecord,
    PurchaseOrderRecord,
    ReceiptRecord,
    SupplierRecord,
)
from .execution import append_decision_trace
from .health import get_or_create_policy, load_bandit


def _normalize_utc(ts: Optional[datetime]) -> datetime:
    if ts is None:
        return datetime.now(timezone.utc)
    return ts if ts.tzinfo is not None else ts.replace(tzinfo=timezone.utc)


def _compute_ordered_supplier_cusum(
    db: Session,
    tenant_id: str,
    supplier_code: str,
):
    """Order completed PO-level delay residuals chronologically by completion received_at."""
    recs = (
        db.query(ReceiptRecord)
        .filter_by(tenant_id=tenant_id, supplier_code=supplier_code)
        .order_by(ReceiptRecord.received_at.asc(), ReceiptRecord.id.asc())
        .all()
    )
    by_po: Dict[str, List[ReceiptRecord]] = defaultdict(list)
    for r in recs:
        by_po[r.po_number].append(r)

    po_map: Dict[str, PurchaseOrderRecord] = {
        p.po_number: p
        for p in db.query(PurchaseOrderRecord).filter_by(tenant_id=tenant_id, supplier_code=supplier_code).all()
    }

    completed_po_events: List[tuple[datetime, int, float]] = []
    for po_num, po_recs in by_po.items():
        po_row = po_map.get(po_num)
        # Include historical receipts without a PO row (e.g., seeded history) or completed POs
        if po_row is not None and not (po_row.feedback_closed or po_row.status == "delivered" or po_row.received_quantity >= po_row.quantity):
            continue
        po_recs.sort(key=lambda x: (_normalize_utc(x.received_at or x.recorded_at), x.id))
        total_q = sum(max(1, int(x.quantity_received)) for x in po_recs)
        weighted_delay = (
            sum(max(1, int(x.quantity_received)) * float(x.actual_lead_days - x.promised_lead_days) for x in po_recs)
            / float(total_q)
        )
        completion_ts = _normalize_utc(po_recs[-1].received_at or po_recs[-1].recorded_at)
        completed_po_events.append((completion_ts, po_recs[-1].id, weighted_delay))

    completed_po_events.sort(key=lambda e: (e[0], e[1]))
    ordered_residuals = [e[2] for e in completed_po_events]
    return detect_supplier_cusum_drift(supplier_code, ordered_residuals), ordered_residuals


def record_receipt_and_close_feedback(
    db: Session,
    tenant_id: str,
    po_number: str,
    quantity_received: int,
    actual_lead_days: float,
    realized_stockout_cost_usd: float = 0.0,
    receipt_idempotency_key: Optional[str] = None,
    received_at: Optional[datetime] = None,
    is_final_receipt: bool = False,
    actor_email: str = "system",
) -> Dict[str, Any]:
    """Record a receipt idempotently and close ACI/CUSUM/Bandit strictly once upon PO completion."""
    po = db.query(PurchaseOrderRecord).filter_by(tenant_id=tenant_id, po_number=po_number).first()
    if not po:
        raise HTTPException(status_code=404, detail=f"PO {po_number} not found")

    idem_key = (receipt_idempotency_key or f"rcpt-{uuid.uuid4().hex}").strip()
    existing = (
        db.query(ReceiptRecord)
        .filter_by(tenant_id=tenant_id, receipt_idempotency_key=idem_key)
        .first()
    )
    if existing:
        return {
            "idempotent_replay": True,
            "receipt_id": existing.id,
            "po_number": po.po_number,
            "po_status": po.status,
            "feedback_closed": po.feedback_closed,
            "aci_update": {},
            "cusum_drift": None,
            "bandit_reward_closed": False,
        }

    event_ts = _normalize_utc(received_at)
    rec = ReceiptRecord(
        tenant_id=tenant_id,
        receipt_idempotency_key=idem_key,
        po_number=po.po_number,
        supplier_code=po.supplier_code,
        sku=po.sku,
        quantity_received=max(1, int(quantity_received)),
        promised_lead_days=float(po.scheduled_days),
        actual_lead_days=float(actual_lead_days),
        realized_stockout_cost_usd=float(realized_stockout_cost_usd),
        received_at=event_ts,
    )
    db.add(rec)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        existing = (
            db.query(ReceiptRecord)
            .filter_by(tenant_id=tenant_id, receipt_idempotency_key=idem_key)
            .first()
        )
        return {
            "idempotent_replay": True,
            "receipt_id": existing.id if existing else None,
            "po_number": po.po_number,
            "po_status": po.status,
            "feedback_closed": po.feedback_closed,
            "aci_update": {},
            "cusum_drift": None,
            "bandit_reward_closed": False,
        }

    po.received_quantity += max(1, int(quantity_received))
    completed_now = po.received_quantity >= po.quantity or is_final_receipt
    if completed_now:
        po.status = "delivered"

    aci_update: Dict[str, Any] = {}
    cusum_res = None
    bandit_updated = False
    aggregated_lead_days: Optional[float] = None

    # Only close ACI / CUSUM / Bandit ONCE when PO reaches completion (aggregates all partial receipts!)
    if completed_now and not po.feedback_closed:
        po_recs = (
            db.query(ReceiptRecord)
            .filter_by(tenant_id=tenant_id, po_number=po.po_number)
            .order_by(ReceiptRecord.received_at.asc(), ReceiptRecord.id.asc())
            .all()
        )
        total_qty = sum(max(1, int(r.quantity_received)) for r in po_recs)
        aggregated_lead_days = (
            sum(max(1, int(r.quantity_received)) * float(r.actual_lead_days) for r in po_recs) / float(total_qty)
        )
        total_realized_so = sum(float(r.realized_stockout_cost_usd or 0.0) for r in po_recs)
        actual_delay = aggregated_lead_days - float(po.scheduled_days)

        # Mark closed BEFORE recomputing CUSUM so this PO is included in completed PO events
        po.feedback_closed = True
        po.completed_at = _normalize_utc(po_recs[-1].received_at or po_recs[-1].recorded_at)
        db.flush()

        sup = db.query(SupplierRecord).filter_by(tenant_id=tenant_id, supplier_code=po.supplier_code).first()
        if sup:
            aci = OnlineACIState(alpha_t=sup.aci_alpha_t)
            if sup.aci_residuals:
                aci.residuals.extend(sup.aci_residuals[-80:])

            # Use exact persisted raw_q90 and issued_bound from forecast time!
            raw_q90 = (
                float(po.predicted_raw_q90_delay)
                if po.predicted_raw_q90_delay is not None
                else float(po.conformal_p90_delay or 0.0)
            )
            issued_bound = (
                float(po.predicted_p90_bound)
                if po.predicted_p90_bound is not None
                else (raw_q90 + float(po.predicted_conformal_margin or aci.current_quantile_margin()))
            )
            aci_update = aci.observe_outcome(
                actual_delay=actual_delay,
                base_upper_pred=raw_q90,
                issued_bound=issued_bound,
            )
            sup.aci_alpha_t = aci.alpha_t
            sup.aci_residuals = list(aci.residuals)

            cusum_res, ordered_residuals = _compute_ordered_supplier_cusum(db, tenant_id, sup.supplier_code)
            sup.cusum_stat = cusum_res.cusum_stat
            sup.observed_mean_delay = cusum_res.observed_mean_delay
            if ordered_residuals:
                sup.observed_late_rate = round(
                    sum(1.0 for d in ordered_residuals if d > 0.0) / float(len(ordered_residuals)), 4
                )

        prop = (
            db.query(DecisionProposalRecord)
            .filter_by(tenant_id=tenant_id, po_number=po.po_number)
            .order_by(DecisionProposalRecord.id.desc())
            .first()
        )
        if prop and prop.realized_reward is None and prop.bandit_context:
            pol_row = get_or_create_policy(db, tenant_id)
            bandit = load_bandit(pol_row)
            do_nothing = max(float(prop.plan_json.get("do_nothing_cost_usd", 1000.0)), 100.0)
            direct_cost = float(prop.plan_json.get("direct_action_cost_usd", 0.0))
            realized_total = direct_cost + total_realized_so
            reward = max(-1.0, min(1.0, (do_nothing - realized_total) / do_nothing))
            bandit.update(prop.bandit_arm_index, prop.bandit_context, reward=reward)
            pol_row.bandit_state = bandit.to_state_dict()
            prop.realized_reward = round(reward, 4)
            bandit_updated = True

            append_decision_trace(
                db=db,
                tenant_id=tenant_id,
                proposal_id=prop.id,
                stage="receipt_feedback",
                actor_email=actor_email,
                model_version=po.forecast_model_version,
                feature_schema_version=po.forecast_schema_version,
                input_snapshot={
                    "po_number": po.po_number,
                    "aggregated_actual_lead_days": round(aggregated_lead_days, 3),
                    "promised_lead_days": float(po.scheduled_days),
                    "total_received_qty": total_qty,
                    "total_realized_stockout_cost_usd": total_realized_so,
                },
                erp_result={
                    "aci_update": aci_update,
                    "cusum_stat": cusum_res.cusum_stat if cusum_res else None,
                    "cusum_alarm": cusum_res.alarm if cusum_res else None,
                    "realized_reward": prop.realized_reward,
                },
            )

    db.commit()
    return {
        "idempotent_replay": False,
        "receipt_id": rec.id,
        "po_number": po.po_number,
        "po_status": po.status,
        "received_quantity": po.received_quantity,
        "ordered_quantity": po.quantity,
        "feedback_closed": po.feedback_closed,
        "aggregated_actual_lead_days": round(aggregated_lead_days, 3) if aggregated_lead_days is not None else None,
        "aci_update": aci_update,
        "cusum_drift": asdict(cusum_res) if cusum_res else None,
        "bandit_reward_closed": bandit_updated,
    }
