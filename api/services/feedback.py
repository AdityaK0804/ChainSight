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

import threading
import time
import uuid
from collections import defaultdict
from dataclasses import asdict
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from leadlock.drift import detect_supplier_cusum_drift
from leadlock.forecast import OnlineACIState

from ..models import (
    DecisionProposalRecord,
    PurchaseOrderRecord,
    ReceiptRecord,
    SKURecord,
    SupplierRecord,
)
from .execution import append_decision_trace
from .health import get_or_create_policy, load_bandit

# Per-tenant threading lock for SQLite multi-threaded API workers (Postgres uses row-level SELECT ... FOR UPDATE)
_RECEIPT_LOCKS_GUARD = threading.Lock()
_RECEIPT_LOCKS: Dict[str, threading.Lock] = {}


def _get_tenant_receipt_lock(tenant_id: str) -> threading.Lock:
    with _RECEIPT_LOCKS_GUARD:
        lock = _RECEIPT_LOCKS.get(tenant_id)
        if lock is None:
            lock = threading.Lock()
            _RECEIPT_LOCKS[tenant_id] = lock
        return lock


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


def _record_receipt_attempt(
    db: Session,
    tenant_id: str,
    po_number: str,
    qty_delta: int,
    actual_lead_days: float,
    realized_stockout_cost_usd: float,
    idem_key: str,
    event_ts: datetime,
    is_final_receipt: bool,
    actor_email: str,
) -> Dict[str, Any]:
    dialect = db.bind.dialect.name if db.bind is not None else "sqlite"

    # Ensure we see latest committed rows and acquire a write lock before reading balances.
    if dialect == "sqlite":
        # Only end an implicit read-only transaction if there are no pending writes in this session.
        if db.in_transaction() and not (db.new or db.dirty or db.deleted):
            db.rollback()
        if not db.in_transaction():
            db.execute(text("BEGIN IMMEDIATE"))
    db.expire_all()

    po_q = db.query(PurchaseOrderRecord).filter_by(tenant_id=tenant_id, po_number=po_number)
    if dialect == "postgresql":
        po_q = po_q.with_for_update()
    po = po_q.first()
    if not po:
        raise HTTPException(status_code=404, detail=f"PO {po_number} not found")
    if po.status == "cancelled":
        raise HTTPException(status_code=409, detail=f"Cannot record receipt for cancelled PO {po_number}.")

    existing = (
        db.query(ReceiptRecord)
        .filter_by(tenant_id=tenant_id, receipt_idempotency_key=idem_key)
        .first()
    )
    if existing:
        sku_row = db.query(SKURecord).filter_by(tenant_id=tenant_id, sku=po.sku).first()
        return {
            "idempotent_replay": True,
            "receipt_id": existing.id,
            "po_number": po.po_number,
            "po_status": po.status,
            "received_quantity": po.received_quantity,
            "ordered_quantity": po.quantity,
            "current_stock": sku_row.current_stock if sku_row else None,
            "warehouse_balances": dict(sku_row.warehouse_balances or {}) if sku_row else None,
            "feedback_closed": po.feedback_closed,
            "aci_update": {},
            "cusum_drift": None,
            "bandit_reward_closed": False,
        }

    rec = ReceiptRecord(
        tenant_id=tenant_id,
        receipt_idempotency_key=idem_key,
        po_number=po.po_number,
        supplier_code=po.supplier_code,
        sku=po.sku,
        quantity_received=qty_delta,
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
        po = db.query(PurchaseOrderRecord).filter_by(tenant_id=tenant_id, po_number=po_number).first()
        sku_row = db.query(SKURecord).filter_by(tenant_id=tenant_id, sku=po.sku).first() if po else None
        return {
            "idempotent_replay": True,
            "receipt_id": existing.id if existing else None,
            "po_number": po_number,
            "po_status": po.status if po else "open",
            "received_quantity": po.received_quantity if po else 0,
            "ordered_quantity": po.quantity if po else 0,
            "current_stock": sku_row.current_stock if sku_row else None,
            "warehouse_balances": dict(sku_row.warehouse_balances or {}) if sku_row else None,
            "feedback_closed": po.feedback_closed if po else False,
            "aci_update": {},
            "cusum_drift": None,
            "bandit_reward_closed": False,
        }

    # Atomic SQL increment prevents lost updates even across concurrent sessions/processes.
    db.query(PurchaseOrderRecord).filter_by(id=po.id, tenant_id=tenant_id).update(
        {"received_quantity": PurchaseOrderRecord.received_quantity + qty_delta},
        synchronize_session=False,
    )
    db.flush()
    db.refresh(po)

    # Update SKU total stock and destination warehouse balance inside the same locked transaction.
    sku_q = db.query(SKURecord).filter_by(tenant_id=tenant_id, sku=po.sku)
    if dialect == "postgresql":
        sku_q = sku_q.with_for_update()
    sku = sku_q.first()
    if sku is not None:
        target_wh = (po.target_warehouse or "WH-MAIN").strip() or "WH-MAIN"
        bal = dict(sku.warehouse_balances or {})
        bal[target_wh] = int(bal.get(target_wh, 0)) + qty_delta
        sku.warehouse_balances = bal
        sku.current_stock = int(sku.current_stock or 0) + qty_delta

    completed_now = po.received_quantity >= po.quantity or is_final_receipt
    if completed_now:
        po.status = "delivered"

    aci_update: Dict[str, Any] = {}
    cusum_res = None
    bandit_updated = False
    aggregated_lead_days: Optional[float] = None

    # Close ACI / CUSUM / Bandit strictly ONCE when PO reaches completion via atomic CAS on feedback_closed.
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
        completion_ts = _normalize_utc(po_recs[-1].received_at or po_recs[-1].recorded_at)

        closed_rows = (
            db.query(PurchaseOrderRecord)
            .filter(
                PurchaseOrderRecord.id == po.id,
                PurchaseOrderRecord.tenant_id == tenant_id,
                PurchaseOrderRecord.feedback_closed.is_(False),
            )
            .update(
                {
                    "feedback_closed": True,
                    "completed_at": completion_ts,
                    "status": "delivered",
                },
                synchronize_session=False,
            )
        )
        db.flush()
        db.refresh(po)

        if closed_rows == 1:
            sup_q = db.query(SupplierRecord).filter_by(tenant_id=tenant_id, supplier_code=po.supplier_code)
            if dialect == "postgresql":
                sup_q = sup_q.with_for_update()
            sup = sup_q.first()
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
        "current_stock": sku.current_stock if sku is not None else None,
        "warehouse_balances": dict(sku.warehouse_balances or {}) if sku is not None else None,
        "feedback_closed": po.feedback_closed,
        "aggregated_actual_lead_days": round(aggregated_lead_days, 3) if aggregated_lead_days is not None else None,
        "aci_update": aci_update,
        "cusum_drift": asdict(cusum_res) if cusum_res else None,
        "bandit_reward_closed": bandit_updated,
    }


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
    """Record a receipt idempotently, update SKU/warehouse stock, and close ACI/CUSUM/Bandit strictly once."""
    qty_delta = max(1, int(quantity_received))
    idem_key = (receipt_idempotency_key or f"rcpt-{uuid.uuid4().hex}").strip()
    event_ts = _normalize_utc(received_at)

    lock = _get_tenant_receipt_lock(tenant_id)
    max_retries = 6
    with lock:
        for attempt in range(max_retries):
            try:
                return _record_receipt_attempt(
                    db=db,
                    tenant_id=tenant_id,
                    po_number=po_number,
                    qty_delta=qty_delta,
                    actual_lead_days=actual_lead_days,
                    realized_stockout_cost_usd=realized_stockout_cost_usd,
                    idem_key=idem_key,
                    event_ts=event_ts,
                    is_final_receipt=is_final_receipt,
                    actor_email=actor_email,
                )
            except OperationalError as exc:
                db.rollback()
                if "locked" in str(exc).lower() and attempt < max_retries - 1:
                    time.sleep(0.02 * (attempt + 1))
                    continue
                raise
    raise HTTPException(status_code=503, detail="Database busy while recording receipt; retry.")
