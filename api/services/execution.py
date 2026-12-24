"""Durable Transactional Outbox with Atomic CAS Lease, Fencing Token, & Immutable Decision Trace.

Execution guarantees & honest boundaries:
    1. Every external ERP write is persisted to `ll_execution_outbox` with a unique
       `(tenant_id, idempotency_key)` BEFORE invoking the external connector.
    2. `dispatch_outbox_item` atomically claims an eligible row (`pending`, `failed_retryable`,
       or expired `in_flight` lease) via a single SQL `UPDATE ... WHERE` with a unique
       `lease_token` and `lease_expires_at`. Concurrent retries against an active live lease
       are rejected (`in_flight_rejected=True`) with zero connector calls and zero mirror writes.
    3. Finalization uses a fenced atomic SQL `UPDATE ... WHERE status='in_flight' AND
       lease_token=:token AND mirror_applied=False`, and applies local warehouse mirror mutations
       inside the exact same DB transaction ONLY when `finalized == 1`. Stale zombie workers
       whose lease was superseded cannot double-mutate local mirror balances.
    4. Honest limitation: local mirror mutation is at-most-once per outbox row, and connectors
       that enforce idempotency keys deduplicate retries after crash-before-commit. However,
       external third-party APIs (such as live Zoho Inventory) are NOT assumed to honor
       `X-Idempotency-Key` natively; crash recovery against unverified remote APIs requires
       remote reconciliation/lookup before blind replay to guarantee remote exactly-once.
"""

from __future__ import annotations

import uuid
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

from sqlalchemy import and_, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from leadlock.connectors import BaseERPConnector, ERPWriteResult

from ..models import (
    DecisionProposalRecord,
    DecisionTraceRecord,
    ExecutionOutboxRecord,
    PurchaseOrderRecord,
    SKURecord,
)
from .connectors import resolve_connector

DEFAULT_LEASE_TTL_SECONDS = 60


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _naive_or_utc_now(reference: Optional[datetime] = None) -> datetime:
    return reference if reference is not None else _utcnow()


def append_decision_trace(
    db: Session,
    tenant_id: str,
    proposal_id: int,
    stage: str,
    actor_email: str = "system",
    model_version: str = "",
    feature_schema_version: str = "",
    input_snapshot: Optional[Dict[str, Any]] = None,
    constraints_snapshot: Optional[Dict[str, Any]] = None,
    proposal_snapshot: Optional[Dict[str, Any]] = None,
    approval_snapshot: Optional[Dict[str, Any]] = None,
    erp_result: Optional[Dict[str, Any]] = None,
) -> DecisionTraceRecord:
    """Append an immutable provenance record to `ll_decision_traces`."""
    row = DecisionTraceRecord(
        tenant_id=tenant_id,
        proposal_id=proposal_id,
        stage=stage,
        actor_email=actor_email,
        model_version=model_version,
        feature_schema_version=feature_schema_version,
        input_snapshot_json=dict(input_snapshot or {}),
        constraints_snapshot_json=dict(constraints_snapshot or {}),
        proposal_snapshot_json=dict(proposal_snapshot or {}),
        approval_snapshot_json=dict(approval_snapshot or {}),
        erp_result_json=dict(erp_result or {}),
    )
    db.add(row)
    return row


def enqueue_outbox_action(
    db: Session,
    tenant_id: str,
    proposal_id: int,
    action_type: str,
    connector_mode: str,
    idempotency_key: str,
    payload: Dict[str, Any],
) -> ExecutionOutboxRecord:
    """Idempotently enqueue an outbound ERP write into `ll_execution_outbox`."""
    existing = (
        db.query(ExecutionOutboxRecord)
        .filter_by(tenant_id=tenant_id, idempotency_key=idempotency_key)
        .first()
    )
    if existing:
        return existing

    row = ExecutionOutboxRecord(
        tenant_id=tenant_id,
        proposal_id=proposal_id,
        action_type=action_type,
        connector_mode=connector_mode,
        idempotency_key=idempotency_key,
        payload_json=dict(payload),
        status="pending",
    )
    db.add(row)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        existing = (
            db.query(ExecutionOutboxRecord)
            .filter_by(tenant_id=tenant_id, idempotency_key=idempotency_key)
            .first()
        )
        if existing is not None:
            return existing
        raise
    return row


async def dispatch_outbox_item(
    db: Session,
    item: ExecutionOutboxRecord,
    connector_override: Optional[BaseERPConnector] = None,
    lease_ttl_seconds: int = DEFAULT_LEASE_TTL_SECONDS,
    now_fn: Callable[[], datetime] = _utcnow,
    fail_before_final_commit: bool = False,
) -> Tuple[bool, Dict[str, Any]]:
    """Atomically claim, execute, and finalize one outbox row using CAS lease + fencing token.

    - Concurrent callers racing on the same `pending` or `failed_retryable` row:
      strictly ONE wins the SQL CAS claim; the loser sees an active `in_flight` lease and
      returns `(False, {"ok": False, "in_flight_rejected": True, ...})` with zero ERP calls
      and zero mirror mutations.
    - Stale lease recovery: if a worker crashed while `in_flight` and `lease_expires_at <= now`,
      a recovery caller atomically claims the row with a new `lease_token`.
    - Fenced finalization: `status='succeeded'` and `mirror_applied=True` plus the local
      `SKURecord.warehouse_balances` update execute inside ONE transaction guarded by
      `WHERE status='in_flight' AND lease_token=:token AND mirror_applied=False`.
    """
    item_id = item.id
    tenant_id = item.tenant_id
    claim_now = now_fn()
    lease_token = uuid.uuid4().hex
    lease_expires = claim_now + timedelta(seconds=max(1, int(lease_ttl_seconds)))

    # 1. Atomic SQL Compare-And-Swap claim (only ONE caller across all sessions can win)
    claimed = (
        db.query(ExecutionOutboxRecord)
        .filter(
            ExecutionOutboxRecord.id == item_id,
            ExecutionOutboxRecord.tenant_id == tenant_id,
            ExecutionOutboxRecord.attempts < ExecutionOutboxRecord.max_attempts,
            or_(
                ExecutionOutboxRecord.status.in_(["pending", "failed_retryable"]),
                and_(
                    ExecutionOutboxRecord.status == "in_flight",
                    ExecutionOutboxRecord.lease_expires_at.is_not(None),
                    ExecutionOutboxRecord.lease_expires_at <= claim_now,
                ),
            ),
        )
        .update(
            {
                "status": "in_flight",
                "lease_token": lease_token,
                "lease_expires_at": lease_expires,
                "attempts": ExecutionOutboxRecord.attempts + 1,
                "updated_at": claim_now,
            },
            synchronize_session=False,
        )
    )
    db.commit()

    # Re-fetch fresh committed state after CAS attempt
    db.expire_all()
    fresh = db.query(ExecutionOutboxRecord).filter_by(id=item_id, tenant_id=tenant_id).first()
    if fresh is None:
        return False, {"ok": False, "outbox_id": item_id, "error": "Outbox item not found."}

    if claimed == 0:
        if fresh.status == "succeeded":
            return True, {
                "ok": True,
                "idempotent_replay": True,
                "outbox_id": fresh.id,
                "connector": fresh.connector_mode,
                "operation": fresh.action_type,
                "idempotency_key": fresh.idempotency_key,
                "external_reference_id": fresh.external_reference_id,
                "payload": fresh.payload_json,
                "error": None,
            }
        if fresh.status == "in_flight":
            return False, {
                "ok": False,
                "in_flight_rejected": True,
                "outbox_id": fresh.id,
                "connector": fresh.connector_mode,
                "operation": fresh.action_type,
                "idempotency_key": fresh.idempotency_key,
                "external_reference_id": fresh.external_reference_id,
                "payload": fresh.payload_json,
                "error": "Outbox item is currently in_flight with an active lease; retry rejected.",
            }
        return False, {
            "ok": False,
            "outbox_id": fresh.id,
            "connector": fresh.connector_mode,
            "operation": fresh.action_type,
            "idempotency_key": fresh.idempotency_key,
            "external_reference_id": fresh.external_reference_id,
            "payload": fresh.payload_json,
            "error": fresh.last_error or "Outbox item exceeded max attempts (dead_letter).",
        }

    # 2. Invoke external connector outside DB transaction (holding our lease_token)
    payload = dict(fresh.payload_json or {})
    action_type = fresh.action_type
    connector_mode = fresh.connector_mode
    idem_key = fresh.idempotency_key
    outbound_idem_key = (
        idem_key
        if idem_key.startswith(f"{tenant_id}:{action_type}:")
        else f"{tenant_id}:{action_type}:{idem_key}"
    )
    attempts_now = int(fresh.attempts)
    max_attempts = int(fresh.max_attempts)

    try:
        connector = resolve_connector(
            mode=connector_mode,
            db=db,
            tenant_id=tenant_id,
            connector_override=connector_override,
        )
        if action_type in ("warehouse_transfer", "rollback_transfer"):
            wb: ERPWriteResult = await connector.create_warehouse_transfer(
                sku=str(payload["sku"]),
                source_warehouse=str(payload["source_warehouse"]),
                dest_warehouse=str(payload["dest_warehouse"]),
                quantity=int(payload["quantity"]),
                idempotency_key=outbound_idem_key,
            )
        elif action_type == "split_po":
            wb = await connector.create_split_purchase_order(
                sku=str(payload["sku"]),
                backup_supplier_id=str(payload["backup_supplier_id"]),
                quantity=int(payload["quantity"]),
                unit_price=float(payload["unit_price"]),
                expected_delivery_iso=str(payload["expected_delivery_iso"]),
                idempotency_key=outbound_idem_key,
            )
        elif action_type == "update_eta":
            wb = await connector.update_purchase_order_eta(
                po_number=str(payload["po_number"]),
                new_expected_delivery_iso=str(payload["new_expected_delivery_iso"]),
                notes=str(payload.get("notes", "")),
                idempotency_key=outbound_idem_key,
            )
        else:
            raise ValueError(f"Unsupported outbox action_type: {action_type}")
    except Exception as exc:
        err_msg = f"{type(exc).__name__}: {exc}"
        next_status = "dead_letter" if attempts_now >= max_attempts else "failed_retryable"
        now_err = now_fn()
        db.query(ExecutionOutboxRecord).filter(
            ExecutionOutboxRecord.id == item_id,
            ExecutionOutboxRecord.tenant_id == tenant_id,
            ExecutionOutboxRecord.status == "in_flight",
            ExecutionOutboxRecord.lease_token == lease_token,
        ).update(
            {
                "status": next_status,
                "last_error": err_msg,
                "lease_expires_at": None,
                "updated_at": now_err,
            },
            synchronize_session=False,
        )
        db.commit()
        return False, {
            "ok": False,
            "outbox_id": item_id,
            "connector": connector_mode,
            "operation": action_type,
            "idempotency_key": idem_key,
            "external_reference_id": None,
            "payload": payload,
            "error": err_msg,
        }

    # Test hook for deterministic simulation of a worker crash AFTER remote ERP success BEFORE local DB commit
    if fail_before_final_commit:
        raise RuntimeError("Simulated worker crash after remote ERP write before local commit")

    # 3. Fenced atomic finalization: transition succeeded + apply local mirror mutation ONCE in ONE transaction!
    if wb.ok:
        now_done = now_fn()
        finalized = (
            db.query(ExecutionOutboxRecord)
            .filter(
                ExecutionOutboxRecord.id == item_id,
                ExecutionOutboxRecord.tenant_id == tenant_id,
                ExecutionOutboxRecord.status == "in_flight",
                ExecutionOutboxRecord.lease_token == lease_token,
                ExecutionOutboxRecord.mirror_applied.is_(False),
            )
            .update(
                {
                    "status": "succeeded",
                    "external_reference_id": wb.external_reference_id,
                    "last_error": None,
                    "lease_expires_at": None,
                    "mirror_applied": True,
                    "completed_at": now_done,
                    "updated_at": now_done,
                },
                synchronize_session=False,
            )
        )
        if finalized == 0:
            # Fencing token was superseded by a stale-lease recovery worker -> roll back & do NOT mutate mirror!
            db.rollback()
            return False, {
                "ok": False,
                "stale_lease_rejected": True,
                "outbox_id": item_id,
                "connector": connector_mode,
                "operation": action_type,
                "idempotency_key": idem_key,
                "external_reference_id": wb.external_reference_id,
                "payload": payload,
                "error": "Fencing token superseded before finalization; local mirror mutation skipped.",
            }

        if action_type in ("warehouse_transfer", "rollback_transfer"):
            sku = db.query(SKURecord).filter_by(tenant_id=tenant_id, sku=str(payload["sku"])).first()
            if sku:
                src = str(payload["source_warehouse"])
                dst = str(payload["dest_warehouse"])
                qty = int(payload["quantity"])
                bal = dict(sku.warehouse_balances or {})
                bal[src] = max(0, int(bal.get(src, 0)) - qty)
                bal[dst] = int(bal.get(dst, 0)) + qty
                sku.warehouse_balances = bal
        elif action_type == "split_po":
            backup_po_num = (wb.external_reference_id or f"PO-BK-{item.proposal_id}-{item.id}").strip()
            existing_backup = (
                db.query(PurchaseOrderRecord)
                .filter_by(tenant_id=tenant_id, po_number=backup_po_num)
                .first()
            )
            if existing_backup is None:
                lead_days = max(1, int(payload.get("lead_time_days", 6)))
                exp_iso = str(payload.get("expected_delivery_iso") or "").strip()
                expected_arr = now_done + timedelta(days=lead_days)
                if exp_iso:
                    try:
                        parsed_dt = datetime.fromisoformat(exp_iso)
                        expected_arr = (
                            parsed_dt if parsed_dt.tzinfo is not None else parsed_dt.replace(tzinfo=timezone.utc)
                        )
                    except ValueError:
                        pass
                db.add(
                    PurchaseOrderRecord(
                        tenant_id=tenant_id,
                        po_number=backup_po_num,
                        sku=str(payload["sku"]),
                        supplier_code=str(payload["backup_supplier_id"]),
                        target_warehouse=str(payload.get("target_warehouse") or "WH-A"),
                        shipping_mode="Backup Express",
                        quantity=max(1, int(payload["quantity"])),
                        unit_price=float(payload["unit_price"]),
                        scheduled_days=lead_days,
                        eta_days_from_now=lead_days,
                        expected_arrival_at=expected_arr,
                        parent_po_number=str(payload.get("parent_po_number") or "") or None,
                        source_proposal_id=item.proposal_id,
                        status="open",
                        order_placed_at=now_done,
                    )
                )
        elif action_type == "update_eta":
            orig_po_num = str(payload.get("po_number") or "").strip()
            new_iso = str(payload.get("new_expected_delivery_iso") or "").strip()
            if orig_po_num and new_iso:
                po_row = (
                    db.query(PurchaseOrderRecord)
                    .filter_by(tenant_id=tenant_id, po_number=orig_po_num)
                    .first()
                )
                if po_row is not None:
                    try:
                        parsed_dt = datetime.fromisoformat(new_iso)
                        expected_arr = (
                            parsed_dt if parsed_dt.tzinfo is not None else parsed_dt.replace(tzinfo=timezone.utc)
                        )
                        po_row.expected_arrival_at = expected_arr
                        po_row.eta_days_from_now = max(
                            0, int(round((expected_arr - now_done).total_seconds() / 86400.0))
                        )
                    except ValueError:
                        pass

        db.commit()
        wb_dict = asdict(wb)
        wb_dict["outbox_id"] = item_id
        if action_type == "rollback_transfer":
            wb_dict["is_rollback"] = True
        return True, wb_dict

    # 4. Connector returned ok=False -> fenced transition back to failed_retryable/dead_letter
    err_msg = wb.error or "Connector returned ok=False"
    next_status = "dead_letter" if attempts_now >= max_attempts else "failed_retryable"
    now_fail = now_fn()
    db.query(ExecutionOutboxRecord).filter(
        ExecutionOutboxRecord.id == item_id,
        ExecutionOutboxRecord.tenant_id == tenant_id,
        ExecutionOutboxRecord.status == "in_flight",
        ExecutionOutboxRecord.lease_token == lease_token,
    ).update(
        {
            "status": next_status,
            "last_error": err_msg,
            "lease_expires_at": None,
            "updated_at": now_fail,
        },
        synchronize_session=False,
    )
    db.commit()
    wb_dict = asdict(wb)
    wb_dict["outbox_id"] = item_id
    return False, wb_dict


async def execute_outbox_for_proposal(
    db: Session,
    prop: DecisionProposalRecord,
    outbox_items: List[ExecutionOutboxRecord],
    connector_override: Optional[BaseERPConnector] = None,
    lease_ttl_seconds: int = DEFAULT_LEASE_TTL_SECONDS,
    now_fn: Callable[[], datetime] = _utcnow,
) -> Tuple[bool, List[Dict[str, Any]]]:
    """Dispatch all eligible outbox items for a proposal; returns `(all_succeeded, writebacks)`."""
    writebacks: List[Dict[str, Any]] = list(prop.erp_writeback_log or [])
    existing_keys = {
        w.get("idempotency_key") for w in writebacks if w.get("ok") and w.get("idempotency_key")
    }
    all_ok = True

    for item in outbox_items:
        ok, wb_dict = await dispatch_outbox_item(
            db,
            item,
            connector_override=connector_override,
            lease_ttl_seconds=lease_ttl_seconds,
            now_fn=now_fn,
        )
        if not ok:
            all_ok = False
            writebacks.append(wb_dict)
        elif wb_dict.get("idempotency_key") not in existing_keys:
            writebacks.append(wb_dict)
            existing_keys.add(wb_dict.get("idempotency_key"))

    prop.erp_writeback_log = writebacks
    db.commit()
    return all_ok, writebacks
