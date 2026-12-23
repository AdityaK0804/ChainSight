"""Durable Transactional Outbox & Immutable Decision Trace Logger.

Execution guarantees:
    1. Every external ERP mutation is persisted to `ll_execution_outbox` with a unique
       `(tenant_id, idempotency_key)` BEFORE invoking the external connector.
    2. An action is marked `succeeded` ONLY after the external connector returns `ok=True`.
    3. Any connector exception, timeout, or non-ok result marks the outbox item `failed_retryable`
       (or `dead_letter` once `attempts >= max_attempts`) and returns cleanly so callers NEVER
       mark a proposal `approved` or leave it stranded in `processing`.
    4. Retrying or recovering after a worker crash replays ONLY non-succeeded outbox rows with
       the exact same `idempotency_key`, guaranteeing zero duplicated ERP writes.
"""

from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from leadlock.connectors import BaseERPConnector, ERPWriteResult

from ..models import DecisionProposalRecord, DecisionTraceRecord, ExecutionOutboxRecord, SKURecord
from .connectors import resolve_connector


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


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
) -> Tuple[bool, Dict[str, Any]]:
    """Execute one outbox row idempotently against its configured ERP connector.

    Returns `(succeeded, writeback_dict)`. Never raises connector timeouts/errors unhandled —
    persists `failed_retryable` so workers or buyers can safely retry without duplicating writes.
    """
    if item.status == "succeeded":
        return True, {
            "ok": True,
            "idempotent_replay": True,
            "outbox_id": item.id,
            "connector": item.connector_mode,
            "operation": item.action_type,
            "idempotency_key": item.idempotency_key,
            "external_reference_id": item.external_reference_id,
            "payload": item.payload_json,
            "error": None,
        }

    if item.status == "dead_letter":
        return False, {
            "ok": False,
            "outbox_id": item.id,
            "connector": item.connector_mode,
            "operation": item.action_type,
            "idempotency_key": item.idempotency_key,
            "external_reference_id": item.external_reference_id,
            "payload": item.payload_json,
            "error": item.last_error or "Outbox item exceeded max attempts (dead_letter).",
        }

    # Mark in-flight durably BEFORE calling external network/connector
    item.status = "in_flight"
    item.attempts += 1
    item.updated_at = _utcnow()
    db.commit()

    payload = item.payload_json or {}
    try:
        connector = resolve_connector(
            mode=item.connector_mode,
            db=db,
            tenant_id=item.tenant_id,
            connector_override=connector_override,
        )
        if item.action_type in ("warehouse_transfer", "rollback_transfer"):
            wb: ERPWriteResult = await connector.create_warehouse_transfer(
                sku=str(payload["sku"]),
                source_warehouse=str(payload["source_warehouse"]),
                dest_warehouse=str(payload["dest_warehouse"]),
                quantity=int(payload["quantity"]),
                idempotency_key=item.idempotency_key,
            )
        elif item.action_type == "split_po":
            wb = await connector.create_split_purchase_order(
                sku=str(payload["sku"]),
                backup_supplier_id=str(payload["backup_supplier_id"]),
                quantity=int(payload["quantity"]),
                unit_price=float(payload["unit_price"]),
                expected_delivery_iso=str(payload["expected_delivery_iso"]),
                idempotency_key=item.idempotency_key,
            )
        elif item.action_type == "update_eta":
            wb = await connector.update_purchase_order_eta(
                po_number=str(payload["po_number"]),
                new_expected_delivery_iso=str(payload["new_expected_delivery_iso"]),
                notes=str(payload.get("notes", "")),
                idempotency_key=item.idempotency_key,
            )
        else:
            raise ValueError(f"Unsupported outbox action_type: {item.action_type}")
    except Exception as exc:
        err_msg = f"{type(exc).__name__}: {exc}"
        item.last_error = err_msg
        item.status = "dead_letter" if item.attempts >= item.max_attempts else "failed_retryable"
        item.updated_at = _utcnow()
        db.commit()
        return False, {
            "ok": False,
            "outbox_id": item.id,
            "connector": item.connector_mode,
            "operation": item.action_type,
            "idempotency_key": item.idempotency_key,
            "external_reference_id": None,
            "payload": payload,
            "error": err_msg,
        }

    if wb.ok:
        item.status = "succeeded"
        item.external_reference_id = wb.external_reference_id
        item.last_error = None
        item.completed_at = _utcnow()
        item.updated_at = _utcnow()

        # Apply local warehouse mirror mutation ONLY AFTER confirmed external write success!
        if item.action_type in ("warehouse_transfer", "rollback_transfer"):
            sku = db.query(SKURecord).filter_by(tenant_id=item.tenant_id, sku=str(payload["sku"])).first()
            if sku:
                src = str(payload["source_warehouse"])
                dst = str(payload["dest_warehouse"])
                qty = int(payload["quantity"])
                bal = dict(sku.warehouse_balances or {})
                bal[src] = max(0, int(bal.get(src, 0)) - qty)
                bal[dst] = int(bal.get(dst, 0)) + qty
                sku.warehouse_balances = bal

        db.commit()
        wb_dict = asdict(wb)
        wb_dict["outbox_id"] = item.id
        if item.action_type == "rollback_transfer":
            wb_dict["is_rollback"] = True
        return True, wb_dict

    item.last_error = wb.error or "Connector returned ok=False"
    item.status = "dead_letter" if item.attempts >= item.max_attempts else "failed_retryable"
    item.updated_at = _utcnow()
    db.commit()
    wb_dict = asdict(wb)
    wb_dict["outbox_id"] = item.id
    return False, wb_dict


async def execute_outbox_for_proposal(
    db: Session,
    prop: DecisionProposalRecord,
    outbox_items: List[ExecutionOutboxRecord],
    connector_override: Optional[BaseERPConnector] = None,
) -> Tuple[bool, List[Dict[str, Any]]]:
    """Dispatch all pending/retryable outbox items for a proposal; returns `(all_succeeded, writebacks)`."""
    writebacks: List[Dict[str, Any]] = list(prop.erp_writeback_log or [])
    existing_keys = {
        w.get("idempotency_key") for w in writebacks if w.get("ok") and w.get("idempotency_key")
    }
    all_ok = True

    for item in outbox_items:
        ok, wb_dict = await dispatch_outbox_item(db, item, connector_override=connector_override)
        if not ok:
            all_ok = False
            writebacks.append(wb_dict)
        elif wb_dict.get("idempotency_key") not in existing_keys:
            writebacks.append(wb_dict)
            existing_keys.add(wb_dict.get("idempotency_key"))

    prop.erp_writeback_log = writebacks
    db.commit()
    return all_ok, writebacks
