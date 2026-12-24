"""ERP Connector Configuration, Bulk CSV Sync, Zoho Sync, and HMAC-Verified Inbound Webhooks Router."""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from sqlalchemy.orm import Session

from leadlock.connectors import StandaloneCSVConnector

from ..auth import AuthContext, require_roles
from ..database import get_db
from ..models import (
    InboundWebhookRecord,
    PurchaseOrderRecord,
    SKURecord,
    TenantConnectorConfigRecord,
)
from ..schemas import CSVSyncRequest, ConnectorConfigUpdateRequest
from ..services.connectors import resolve_connector
from ..services.feedback import record_receipt_and_close_feedback

router = APIRouter()

_FORBIDDEN_DEFAULT_WEBHOOK_SECRET = "leadlock-webhook-secret"


def _get_or_create_connector_cfg(db: Session, tenant_id: str) -> TenantConnectorConfigRecord:
    cfg = db.query(TenantConnectorConfigRecord).filter_by(tenant_id=tenant_id).first()
    if cfg is None:
        cfg = TenantConnectorConfigRecord(tenant_id=tenant_id, webhook_signing_secret="")
        db.add(cfg)
        db.commit()
        db.refresh(cfg)
    return cfg


def _serialize_cfg(cfg: TenantConnectorConfigRecord) -> Dict[str, Any]:
    secret = (cfg.webhook_signing_secret or "").strip()
    has_valid_secret = bool(secret and secret != _FORBIDDEN_DEFAULT_WEBHOOK_SECRET)
    return {
        "tenant_id": cfg.tenant_id,
        "connector_type": cfg.connector_type,
        "zoho_org_id": cfg.zoho_org_id,
        "zoho_base_url": cfg.zoho_base_url,
        "zoho_accounts_url": cfg.zoho_accounts_url,
        "has_zoho_access_token": bool(cfg.zoho_access_token),
        "has_zoho_refresh_credentials": bool(cfg.zoho_refresh_token and cfg.zoho_client_id and cfg.zoho_client_secret),
        "zoho_item_id_map": dict(cfg.zoho_item_id_map or {}),
        "zoho_warehouse_id_map": dict(cfg.zoho_warehouse_id_map or {}),
        "zoho_vendor_id_map": dict(cfg.zoho_vendor_id_map or {}),
        "outbound_webhook_url": cfg.outbound_webhook_url,
        "has_webhook_signing_secret": has_valid_secret,
        "is_live_mode": cfg.is_live_mode,
        "inbound_webhook_path": f"/v1/webhooks/erp/{cfg.tenant_id}/{cfg.connector_type}",
    }


def _reconcile_warehouse_balances(existing_balances: Dict[str, int], new_total: int, target_wh: Optional[str]) -> Dict[str, int]:
    """Keep warehouse_balances strictly consistent with current_stock on CSV import."""
    bal = {str(k): max(0, int(v)) for k, v in (existing_balances or {}).items()}
    if target_wh:
        bal[target_wh] = max(0, int(new_total))
        return bal
    if not bal:
        return {"WH-MAIN": max(0, int(new_total))}
    if len(bal) == 1:
        only_wh = next(iter(bal.keys()))
        return {only_wh: max(0, int(new_total))}
    if new_total <= 0:
        return {k: 0 for k in bal}

    old_sum = sum(bal.values())
    if old_sum <= 0:
        first_wh = sorted(bal.keys())[0]
        return {k: (new_total if k == first_wh else 0) for k in bal}

    # Largest-remainder proportional allocation so sum(bal.values()) == new_total exactly.
    raw_shares = [(k, (bal[k] * new_total) / float(old_sum)) for k in sorted(bal.keys())]
    floors = {k: int(math.floor(share)) for k, share in raw_shares}
    remainder = int(new_total) - sum(floors.values())
    remainders_sorted = sorted(raw_shares, key=lambda pair: (pair[1] - math.floor(pair[1])), reverse=True)
    for idx in range(max(0, remainder)):
        k = remainders_sorted[idx % len(remainders_sorted)][0]
        floors[k] += 1
    return floors


def _parse_webhook_int(data: Dict[str, Any], key: str, default: Optional[int] = None, *, min_val: Optional[int] = None) -> int:
    raw = data.get(key, default)
    if raw is None or isinstance(raw, bool):
        raise HTTPException(status_code=422, detail=f"Invalid integer field data.{key}.")
    try:
        fval = float(raw)
    except (TypeError, ValueError):
        raise HTTPException(status_code=422, detail=f"Field data.{key} must be a finite integer.")
    if not math.isfinite(fval) or not fval.is_integer():
        raise HTTPException(status_code=422, detail=f"Field data.{key} must be a finite integer.")
    ival = int(fval)
    if min_val is not None and ival < min_val:
        raise HTTPException(status_code=422, detail=f"Field data.{key} must be >= {min_val}.")
    return ival


def _parse_webhook_float(data: Dict[str, Any], key: str, default: Optional[float] = None, *, min_val: Optional[float] = None) -> float:
    raw = data.get(key, default)
    if raw is None or isinstance(raw, bool):
        raise HTTPException(status_code=422, detail=f"Invalid numeric field data.{key}.")
    try:
        fval = float(raw)
    except (TypeError, ValueError):
        raise HTTPException(status_code=422, detail=f"Field data.{key} must be a finite number.")
    if not math.isfinite(fval):
        raise HTTPException(status_code=422, detail=f"Field data.{key} must be a finite number.")
    if min_val is not None and fval < min_val:
        raise HTTPException(status_code=422, detail=f"Field data.{key} must be >= {min_val}.")
    return fval


@router.get("/v1/connectors/config", tags=["ERP Connectors"])
def get_connector_config(
    auth: AuthContext = Depends(require_roles("owner")),
    db: Session = Depends(get_db),
):
    cfg = _get_or_create_connector_cfg(db, auth.tenant_id)
    return _serialize_cfg(cfg)


@router.post("/v1/connectors/webhook-secret/rotate", tags=["ERP Connectors"])
def rotate_webhook_signing_secret(
    auth: AuthContext = Depends(require_roles("owner")),
    db: Session = Depends(get_db),
):
    """Generate a cryptographically random per-workspace webhook HMAC secret (shown once)."""
    if os.getenv("LEADLOCK_LOCAL_ACTIONS_ONLY") == "1":
        raise HTTPException(status_code=403, detail="External ERP webhooks are disabled on this public deployment.")
    cfg = _get_or_create_connector_cfg(db, auth.tenant_id)
    new_secret = f"whsec_{secrets.token_hex(24)}"
    cfg.webhook_signing_secret = new_secret
    cfg.updated_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(cfg)
    return {
        "tenant_id": cfg.tenant_id,
        "webhook_signing_secret": new_secret,
        "inbound_webhook_path": f"/v1/webhooks/erp/{cfg.tenant_id}/{cfg.connector_type}",
        "notice": "Save this webhook signing secret now; it will not be returned again.",
    }


@router.put("/v1/connectors/config", tags=["ERP Connectors"])
def update_connector_config(
    req: ConnectorConfigUpdateRequest,
    auth: AuthContext = Depends(require_roles("owner")),
    db: Session = Depends(get_db),
):
    cfg = _get_or_create_connector_cfg(db, auth.tenant_id)
    if os.getenv("LEADLOCK_LOCAL_ACTIONS_ONLY") == "1" and (
        req.is_live_mode
        or req.zoho_access_token
        or req.zoho_refresh_token
        or req.outbound_webhook_url
        or req.webhook_signing_secret
    ):
        raise HTTPException(status_code=403, detail="Live ERP credentials and external webhooks are disabled here.")
    cfg.connector_type = req.connector_type
    if req.zoho_org_id is not None:
        cfg.zoho_org_id = req.zoho_org_id.strip()
    if req.zoho_base_url is not None:
        cfg.zoho_base_url = req.zoho_base_url.strip()
    if req.zoho_access_token is not None:
        cfg.zoho_access_token = req.zoho_access_token.strip()
    if req.zoho_refresh_token is not None:
        cfg.zoho_refresh_token = req.zoho_refresh_token.strip()
    if req.zoho_client_id is not None:
        cfg.zoho_client_id = req.zoho_client_id.strip()
    if req.zoho_client_secret is not None:
        cfg.zoho_client_secret = req.zoho_client_secret.strip()
    if req.zoho_accounts_url is not None:
        cfg.zoho_accounts_url = req.zoho_accounts_url.strip()
    if req.zoho_item_id_map is not None:
        cfg.zoho_item_id_map = dict(req.zoho_item_id_map)
    if req.zoho_warehouse_id_map is not None:
        cfg.zoho_warehouse_id_map = dict(req.zoho_warehouse_id_map)
    if req.zoho_vendor_id_map is not None:
        cfg.zoho_vendor_id_map = dict(req.zoho_vendor_id_map)
    if req.outbound_webhook_url is not None:
        cfg.outbound_webhook_url = req.outbound_webhook_url.strip()
    if req.webhook_signing_secret is not None:
        cleaned_secret = req.webhook_signing_secret.strip()
        if cleaned_secret == _FORBIDDEN_DEFAULT_WEBHOOK_SECRET:
            raise HTTPException(status_code=422, detail="Refusing deprecated public default webhook signing secret.")
        cfg.webhook_signing_secret = cleaned_secret
    if req.is_live_mode is not None:
        cfg.is_live_mode = req.is_live_mode
    cfg.updated_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(cfg)
    return _serialize_cfg(cfg)


@router.post("/v1/connectors/sync/csv", tags=["ERP Connectors"])
def sync_inventory_csv(
    req: CSVSyncRequest,
    auth: AuthContext = Depends(require_roles("owner", "buyer")),
    db: Session = Depends(get_db),
):
    try:
        rows = StandaloneCSVConnector.parse_inventory_csv(req.csv_text)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))

    existing_map = {k.sku: k for k in db.query(SKURecord).filter_by(tenant_id=auth.tenant_id).all()}
    to_insert: List[SKURecord] = []
    for row in rows:
        existing = existing_map.get(row["sku"])
        target_wh = row.get("warehouse")
        if existing:
            existing.name = row["name"]
            new_balances = _reconcile_warehouse_balances(
                dict(existing.warehouse_balances or {}),
                int(row["current_stock"]),
                target_wh,
            )
            existing.warehouse_balances = new_balances
            existing.current_stock = sum(int(v) for v in new_balances.values())
            existing.unit_cost = row["unit_cost"]
            existing.daily_demand = row["daily_demand"]
            existing.reorder_point = row["reorder_point"]
        else:
            wh_name = target_wh or "WH-MAIN"
            rec = SKURecord(
                tenant_id=auth.tenant_id,
                sku=row["sku"],
                name=row["name"],
                primary_supplier_code="UNASSIGNED",
                current_stock=row["current_stock"],
                reorder_point=row["reorder_point"],
                unit_cost=row["unit_cost"],
                daily_demand=row["daily_demand"],
                warehouse_balances={wh_name: row["current_stock"]},
            )
            to_insert.append(rec)
            existing_map[row["sku"]] = rec
    if to_insert:
        db.bulk_save_objects(to_insert)
    db.commit()
    return {"synced_skus": len(rows), "connector": "standalone_csv", "tenant_id": auth.tenant_id}


@router.post("/v1/connectors/sync/zoho", tags=["ERP Connectors"])
async def sync_from_zoho_sandbox(
    live: bool = False,
    auth: AuthContext = Depends(require_roles("owner", "buyer")),
    db: Session = Depends(get_db),
):
    """Pull open POs & multi-warehouse balances from Zoho Inventory (explicitly separated sandbox vs live)."""
    mode = "zoho_live" if live else "zoho_sandbox"
    zoho = resolve_connector(mode=mode, db=db, tenant_id=auth.tenant_id)
    pos = await zoho.fetch_open_pos()
    items = await zoho.fetch_warehouse_balances()
    return {
        "connector": zoho.name,
        "is_sandbox": not live,
        "tenant_id": auth.tenant_id,
        "pulled_open_pos": len(pos),
        "pulled_items": len(items),
        "sample_po": pos[0] if pos else None,
        "sample_item": items[0] if items else None,
    }


@router.post("/v1/webhooks/erp/{tenant_id}/{connector}", tags=["ERP Connectors"])
async def receive_erp_webhook(
    tenant_id: str,
    connector: str,
    request: Request,
    x_leadlock_signature: Optional[str] = Header(default=None),
    x_idempotency_key: Optional[str] = Header(default=None),
    db: Session = Depends(get_db),
):
    """HMAC-SHA256 verified inbound webhook for real-time ERP events (Zoho / Odoo / Cin7 / SAP)."""
    if os.getenv("LEADLOCK_LOCAL_ACTIONS_ONLY") == "1":
        raise HTTPException(status_code=403, detail="Inbound ERP webhooks are disabled on this public deployment.")

    cfg = db.query(TenantConnectorConfigRecord).filter_by(tenant_id=tenant_id).first()
    secret = (cfg.webhook_signing_secret or "").strip() if cfg else ""
    if not cfg or not secret or secret == _FORBIDDEN_DEFAULT_WEBHOOK_SECRET:
        raise HTTPException(
            status_code=404,
            detail="Tenant webhook connector is not configured with a workspace signing secret.",
        )

    raw_body = await request.body()
    expected_sig = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()

    if not x_leadlock_signature or not hmac.compare_digest(x_leadlock_signature.strip(), expected_sig):
        raise HTTPException(status_code=401, detail="Invalid or missing X-Leadlock-Signature HMAC.")

    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise HTTPException(status_code=400, detail="Invalid JSON payload.")

    if not isinstance(payload, dict):
        raise HTTPException(status_code=422, detail="Webhook payload must be a JSON object.")

    event_type = str(payload.get("event_type") or "").strip()
    data = payload.get("data")
    if not isinstance(data, dict):
        raise HTTPException(status_code=422, detail="Webhook payload 'data' must be a JSON object.")
    idem_key = (x_idempotency_key or str(payload.get("event_id") or "") or str(uuid.uuid4())).strip()

    existing = (
        db.query(InboundWebhookRecord)
        .filter_by(tenant_id=tenant_id, idempotency_key=idem_key)
        .first()
    )
    if existing:
        return {"idempotent_replay": True, "webhook_id": existing.id, "event_type": existing.event_type}

    result: Dict[str, Any] = {}
    now_utc = datetime.now(timezone.utc)

    if event_type == "purchase_order_upsert":
        po_num = str(data.get("po_number") or "").strip()
        if not po_num:
            raise HTTPException(status_code=422, detail="data.po_number is required.")
        po = db.query(PurchaseOrderRecord).filter_by(tenant_id=tenant_id, po_number=po_num).first()
        if po:
            if "quantity" in data:
                po.quantity = _parse_webhook_int(data, "quantity", min_val=1)
            if "unit_price" in data:
                po.unit_price = _parse_webhook_float(data, "unit_price", min_val=0.01)
            if "eta_days_from_now" in data:
                eta_days = _parse_webhook_int(data, "eta_days_from_now", min_val=-60)
                po.eta_days_from_now = eta_days
                po.expected_arrival_at = now_utc + timedelta(days=eta_days)
            if "status" in data:
                po.status = str(data["status"])
            if "shipping_mode" in data:
                po.shipping_mode = str(data["shipping_mode"])
        else:
            from ..models import SupplierRecord
            from ..services.forecasting import score_and_persist_po_forecast

            qty = _parse_webhook_int(data, "quantity", default=1, min_val=1)
            price = _parse_webhook_float(data, "unit_price", default=10.0, min_val=0.01)
            sched_days = _parse_webhook_int(data, "scheduled_days", default=10, min_val=1)
            eta_days = _parse_webhook_int(data, "eta_days_from_now", default=7, min_val=-60)
            po = PurchaseOrderRecord(
                tenant_id=tenant_id,
                po_number=po_num,
                sku=str(data.get("sku", "UNKNOWN")),
                supplier_code=str(data.get("supplier_code", "UNKNOWN")),
                target_warehouse=str(data.get("target_warehouse", "WH-A")),
                shipping_mode=str(data.get("shipping_mode", "Standard Class")),
                quantity=qty,
                unit_price=price,
                scheduled_days=sched_days,
                eta_days_from_now=eta_days,
                expected_arrival_at=now_utc + timedelta(days=eta_days),
                status=str(data.get("status", "open")),
            )
            db.add(po)
            db.flush()
            sku_row = db.query(SKURecord).filter_by(tenant_id=tenant_id, sku=po.sku).first()
            sup_row = db.query(SupplierRecord).filter_by(tenant_id=tenant_id, supplier_code=po.supplier_code).first()
            score_and_persist_po_forecast(
                db=db,
                tenant_id=tenant_id,
                po=po,
                sku=sku_row,
                sup=sup_row,
                as_of_ts=po.order_placed_at,
                source="order_placement",
            )
        result = {"po_number": po_num, "synced": True}

    elif event_type == "stock_adjustment":
        sku_code = str(data.get("sku") or "").strip()
        if not sku_code:
            raise HTTPException(status_code=422, detail="data.sku is required.")
        wh = str(data.get("warehouse") or "WH-A").strip()
        new_qty = _parse_webhook_int(data, "quantity", min_val=0)
        sku = db.query(SKURecord).filter_by(tenant_id=tenant_id, sku=sku_code).first()
        if not sku:
            raise HTTPException(status_code=404, detail=f"SKU {sku_code} not found in tenant mirror.")
        bal = dict(sku.warehouse_balances or {})
        bal[wh] = new_qty
        sku.warehouse_balances = bal
        sku.current_stock = sum(int(v) for v in bal.values())
        result = {"sku": sku_code, "warehouse": wh, "new_warehouse_qty": bal[wh], "total_stock": sku.current_stock}

    elif event_type == "purchase_receive":
        po_num = str(data.get("po_number") or "").strip()
        if not po_num:
            raise HTTPException(status_code=422, detail="data.po_number is required.")
        qty_rec = _parse_webhook_int(data, "quantity_received", min_val=1)
        actual_lt = _parse_webhook_float(data, "actual_lead_days", default=10.0, min_val=0.01)
        realized_so = _parse_webhook_float(data, "realized_stockout_cost_usd", default=0.0, min_val=0.0)
        rec_ts_raw = data.get("received_at")
        rec_ts = None
        if isinstance(rec_ts_raw, str) and rec_ts_raw.strip():
            try:
                rec_ts = datetime.fromisoformat(rec_ts_raw.strip())
            except ValueError:
                raise HTTPException(status_code=422, detail="Invalid ISO-8601 timestamp in data.received_at.")

        fb = record_receipt_and_close_feedback(
            db=db,
            tenant_id=tenant_id,
            po_number=po_num,
            quantity_received=qty_rec,
            actual_lead_days=actual_lt,
            realized_stockout_cost_usd=realized_so,
            receipt_idempotency_key=f"wh-{idem_key}",
            received_at=rec_ts,
            is_final_receipt=bool(data.get("is_final_receipt", False)),
            actor_email=f"webhook:{connector}",
        )
        cusum_info = fb.get("cusum_drift") or {}
        result = {
            "po_number": fb["po_number"],
            "po_status": fb["po_status"],
            "current_stock": fb.get("current_stock"),
            "cusum_alarm": bool(cusum_info.get("alarm", False)),
            "rl_closed": bool(fb.get("bandit_reward_closed", False)),
            "feedback_closed": bool(fb.get("feedback_closed", False)),
        }
    else:
        raise HTTPException(status_code=400, detail=f"Unsupported ERP webhook event_type: {event_type}")

    rec_row = InboundWebhookRecord(
        tenant_id=tenant_id,
        connector=connector,
        event_type=event_type,
        idempotency_key=idem_key,
        payload_json=payload,
        status="processed",
    )
    db.add(rec_row)
    db.commit()
    db.refresh(rec_row)
    return {"webhook_id": rec_row.id, "connector": connector, "event_type": event_type, "result": result}
