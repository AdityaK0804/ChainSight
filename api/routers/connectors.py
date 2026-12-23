"""ERP Connector Configuration, Bulk CSV Sync, Zoho Sync, and HMAC-Verified Inbound Webhooks Router."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import uuid
from datetime import datetime, timezone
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


def _get_or_create_connector_cfg(db: Session, tenant_id: str) -> TenantConnectorConfigRecord:
    cfg = db.query(TenantConnectorConfigRecord).filter_by(tenant_id=tenant_id).first()
    if cfg is None:
        cfg = TenantConnectorConfigRecord(tenant_id=tenant_id)
        db.add(cfg)
        db.commit()
        db.refresh(cfg)
    return cfg


def _serialize_cfg(cfg: TenantConnectorConfigRecord) -> Dict[str, Any]:
    return {
        "tenant_id": cfg.tenant_id,
        "connector_type": cfg.connector_type,
        "zoho_org_id": cfg.zoho_org_id,
        "zoho_base_url": cfg.zoho_base_url,
        "has_zoho_access_token": bool(cfg.zoho_access_token),
        "outbound_webhook_url": cfg.outbound_webhook_url,
        "has_webhook_signing_secret": bool(cfg.webhook_signing_secret),
        "is_live_mode": cfg.is_live_mode,
        "inbound_webhook_path": f"/v1/webhooks/erp/{cfg.tenant_id}/{cfg.connector_type}",
    }


@router.get("/v1/connectors/config", tags=["ERP Connectors"])
def get_connector_config(
    auth: AuthContext = Depends(require_roles("owner")),
    db: Session = Depends(get_db),
):
    cfg = _get_or_create_connector_cfg(db, auth.tenant_id)
    return _serialize_cfg(cfg)


@router.put("/v1/connectors/config", tags=["ERP Connectors"])
def update_connector_config(
    req: ConnectorConfigUpdateRequest,
    auth: AuthContext = Depends(require_roles("owner")),
    db: Session = Depends(get_db),
):
    cfg = _get_or_create_connector_cfg(db, auth.tenant_id)
    if os.getenv("LEADLOCK_LOCAL_ACTIONS_ONLY") == "1" and (
        req.is_live_mode or req.zoho_access_token or req.outbound_webhook_url
    ):
        raise HTTPException(status_code=403, detail="Live ERP credentials and outbound URLs are disabled here.")
    cfg.connector_type = req.connector_type
    if req.zoho_org_id is not None:
        cfg.zoho_org_id = req.zoho_org_id.strip()
    if req.zoho_base_url is not None:
        cfg.zoho_base_url = req.zoho_base_url.strip()
    if req.zoho_access_token is not None:
        cfg.zoho_access_token = req.zoho_access_token.strip()
    if req.outbound_webhook_url is not None:
        cfg.outbound_webhook_url = req.outbound_webhook_url.strip()
    if req.webhook_signing_secret is not None:
        cfg.webhook_signing_secret = req.webhook_signing_secret.strip()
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
        raise HTTPException(status_code=400, detail=str(exc))

    existing_map = {k.sku: k for k in db.query(SKURecord).filter_by(tenant_id=auth.tenant_id).all()}
    to_insert: List[SKURecord] = []
    for row in rows:
        existing = existing_map.get(row["sku"])
        if existing:
            existing.name = row["name"]
            existing.current_stock = row["current_stock"]
            existing.unit_cost = row["unit_cost"]
            existing.daily_demand = row["daily_demand"]
            existing.reorder_point = row["reorder_point"]
        else:
            rec = SKURecord(
                tenant_id=auth.tenant_id,
                sku=row["sku"],
                name=row["name"],
                primary_supplier_code="UNASSIGNED",
                current_stock=row["current_stock"],
                reorder_point=row["reorder_point"],
                unit_cost=row["unit_cost"],
                daily_demand=row["daily_demand"],
                warehouse_balances={"WH-MAIN": row["current_stock"]},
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
    cfg = db.query(TenantConnectorConfigRecord).filter_by(tenant_id=tenant_id).first()
    if not cfg or not cfg.webhook_signing_secret:
        raise HTTPException(status_code=404, detail="Tenant webhook connector not configured.")

    raw_body = await request.body()
    expected_sig = hmac.new(cfg.webhook_signing_secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()

    if not x_leadlock_signature or not hmac.compare_digest(x_leadlock_signature.strip(), expected_sig):
        raise HTTPException(status_code=401, detail="Invalid or missing X-Leadlock-Signature HMAC.")

    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="Invalid JSON payload.")

    event_type = str(payload.get("event_type") or "").strip()
    data = payload.get("data") or {}
    idem_key = (x_idempotency_key or payload.get("event_id") or str(uuid.uuid4())).strip()

    existing = (
        db.query(InboundWebhookRecord)
        .filter_by(tenant_id=tenant_id, idempotency_key=idem_key)
        .first()
    )
    if existing:
        return {"idempotent_replay": True, "webhook_id": existing.id, "event_type": existing.event_type}

    result: Dict[str, Any] = {}

    if event_type == "purchase_order_upsert":
        po_num = str(data.get("po_number") or "").strip()
        if not po_num:
            raise HTTPException(status_code=400, detail="data.po_number is required.")
        po = db.query(PurchaseOrderRecord).filter_by(tenant_id=tenant_id, po_number=po_num).first()
        if po:
            po.quantity = int(data.get("quantity", po.quantity))
            po.unit_price = float(data.get("unit_price", po.unit_price))
            po.eta_days_from_now = int(data.get("eta_days_from_now", po.eta_days_from_now))
            po.status = str(data.get("status", po.status))
            if "shipping_mode" in data:
                po.shipping_mode = str(data["shipping_mode"])
        else:
            from ..models import SupplierRecord
            from ..services.forecasting import score_and_persist_po_forecast

            po = PurchaseOrderRecord(
                tenant_id=tenant_id,
                po_number=po_num,
                sku=str(data.get("sku", "UNKNOWN")),
                supplier_code=str(data.get("supplier_code", "UNKNOWN")),
                target_warehouse=str(data.get("target_warehouse", "WH-A")),
                shipping_mode=str(data.get("shipping_mode", "Standard Class")),
                quantity=int(data.get("quantity", 1)),
                unit_price=float(data.get("unit_price", 10.0)),
                scheduled_days=int(data.get("scheduled_days", 10)),
                eta_days_from_now=int(data.get("eta_days_from_now", 7)),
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
        wh = str(data.get("warehouse") or "WH-A").strip()
        new_qty = int(data.get("quantity", 0))
        sku = db.query(SKURecord).filter_by(tenant_id=tenant_id, sku=sku_code).first()
        if not sku:
            raise HTTPException(status_code=404, detail=f"SKU {sku_code} not found in tenant mirror.")
        bal = dict(sku.warehouse_balances or {})
        bal[wh] = max(0, new_qty)
        sku.warehouse_balances = bal
        sku.current_stock = sum(int(v) for v in bal.values())
        result = {"sku": sku_code, "warehouse": wh, "new_warehouse_qty": bal[wh], "total_stock": sku.current_stock}

    elif event_type == "purchase_receive":
        po_num = str(data.get("po_number") or "").strip()
        qty_rec = int(data.get("quantity_received", 0))
        actual_lt = float(data.get("actual_lead_days", 10.0))
        realized_so = float(data.get("realized_stockout_cost_usd", 0.0))
        rec_ts_raw = data.get("received_at")
        rec_ts = datetime.fromisoformat(rec_ts_raw) if isinstance(rec_ts_raw, str) and rec_ts_raw else None

        fb = record_receipt_and_close_feedback(
            db=db,
            tenant_id=tenant_id,
            po_number=po_num,
            quantity_received=max(1, qty_rec),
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
