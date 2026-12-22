"""Step C Router: Per-Tenant ERP Connector Config, HMAC Inbound ERP Webhooks, & PDF Attachment Ingestion."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import uuid
from dataclasses import asdict
from datetime import datetime, timezone
from typing import Any, Dict, Literal, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from leadlock.drift import detect_supplier_cusum_drift
from leadlock.feedback import LinUCBBandit
from leadlock.forecast import OnlineACIState
from leadlock.parser import extract_text_from_attachment

from .auth import AuthContext, require_roles
from .database import get_db
from .models import (
    AutonomyPolicyRecord,
    DecisionProposalRecord,
    InboundWebhookRecord,
    PurchaseOrderRecord,
    ReceiptRecord,
    SKURecord,
    SupplierRecord,
    TenantConnectorConfigRecord,
)

router = APIRouter()


class ConnectorConfigUpdateRequest(BaseModel):
    connector_type: Literal["standalone_csv", "zoho_inventory", "generic_webhook"]
    zoho_org_id: Optional[str] = None
    zoho_base_url: Optional[str] = None
    zoho_access_token: Optional[str] = None
    outbound_webhook_url: Optional[str] = None
    webhook_signing_secret: Optional[str] = Field(default=None, min_length=8)
    is_live_mode: Optional[bool] = None


class EmailWithAttachmentRequest(BaseModel):
    sender_email: str = "ops@supplier.example"
    email_body: str = ""
    attachment_filename: str = Field(..., min_length=3)
    attachment_base64: str = Field(..., min_length=4)
    idempotency_key: Optional[str] = None
    connector: Literal["standalone_csv", "zoho_sandbox"] = "standalone_csv"
    prefer_llm: bool = True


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
async def get_connector_config(
    auth: AuthContext = Depends(require_roles("owner")),
    db: Session = Depends(get_db),
):
    """Owner-only: inspect active workspace ERP connector configuration (secrets masked)."""
    cfg = _get_or_create_connector_cfg(db, auth.tenant_id)
    return _serialize_cfg(cfg)


@router.put("/v1/connectors/config", tags=["ERP Connectors"])
async def update_connector_config(
    req: ConnectorConfigUpdateRequest,
    auth: AuthContext = Depends(require_roles("owner")),
    db: Session = Depends(get_db),
):
    """Owner-only: configure Zoho Inventory, Generic HMAC Webhook, or Standalone CSV adapter."""
    cfg = _get_or_create_connector_cfg(db, auth.tenant_id)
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


@router.post("/v1/webhooks/erp/{tenant_id}/{connector}", tags=["ERP Connectors"])
async def receive_erp_webhook(
    tenant_id: str,
    connector: str,
    request: Request,
    x_leadlock_signature: Optional[str] = Header(default=None),
    x_idempotency_key: Optional[str] = Header(default=None),
    db: Session = Depends(get_db),
):
    """HMAC-SHA256 verified inbound webhook for real-time ERP events (Zoho / Odoo / Cin7 / SAP).

    Supported event_type values:
      - purchase_order_upsert: syncs open PO into Leadlock mirror
      - stock_adjustment: updates warehouse balance & total stock
      - purchase_receive: records actual receipt and closes Online ACI + CUSUM + LinUCB RL loop
    """
    cfg = db.query(TenantConnectorConfigRecord).filter_by(tenant_id=tenant_id).first()
    if not cfg or not cfg.webhook_signing_secret:
        raise HTTPException(status_code=404, detail="Tenant webhook connector not configured.")

    raw_body = await request.body()
    expected_sig = hmac.new(
        cfg.webhook_signing_secret.encode("utf-8"), raw_body, hashlib.sha256
    ).hexdigest()

    if not x_leadlock_signature or not hmac.compare_digest(x_leadlock_signature.strip(), expected_sig):
        raise HTTPException(status_code=401, detail="Invalid or missing X-Leadlock-Signature HMAC.")

    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="Invalid JSON payload.")

    event_type = str(payload.get("event_type") or "").strip()
    data = payload.get("data") or {}
    idem_key = (x_idempotency_key or payload.get("event_id") or str(uuid.uuid4())).strip()

    existing = db.query(InboundWebhookRecord).filter_by(
        tenant_id=tenant_id, idempotency_key=idem_key
    ).first()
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
        else:
            po = PurchaseOrderRecord(
                tenant_id=tenant_id,
                po_number=po_num,
                sku=str(data.get("sku", "UNKNOWN")),
                supplier_code=str(data.get("supplier_code", "UNKNOWN")),
                target_warehouse=str(data.get("target_warehouse", "WH-A")),
                quantity=int(data.get("quantity", 1)),
                unit_price=float(data.get("unit_price", 10.0)),
                scheduled_days=int(data.get("scheduled_days", 10)),
                eta_days_from_now=int(data.get("eta_days_from_now", 7)),
                status=str(data.get("status", "open")),
            )
            db.add(po)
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
        po = db.query(PurchaseOrderRecord).filter_by(tenant_id=tenant_id, po_number=po_num).first()
        if not po:
            raise HTTPException(status_code=404, detail=f"PO {po_num} not found in tenant mirror.")

        db.add(
            ReceiptRecord(
                tenant_id=tenant_id,
                po_number=po.po_number,
                supplier_code=po.supplier_code,
                sku=po.sku,
                quantity_received=max(1, qty_rec),
                promised_lead_days=float(po.scheduled_days),
                actual_lead_days=actual_lt,
                realized_stockout_cost_usd=realized_so,
            )
        )
        po.received_quantity += max(1, qty_rec)
        if po.received_quantity >= po.quantity:
            po.status = "delivered"

        sup = db.query(SupplierRecord).filter_by(tenant_id=tenant_id, supplier_code=po.supplier_code).first()
        cusum_alarm = False
        if sup:
            actual_delay = actual_lt - float(po.scheduled_days)
            aci = OnlineACIState(alpha_t=sup.aci_alpha_t)
            if sup.aci_residuals:
                aci.residuals.extend(sup.aci_residuals[-80:])
            aci.update(actual_delay=actual_delay, base_upper_pred=max(0.0, po.conformal_p90_delay - 1.0))
            sup.aci_alpha_t = aci.alpha_t
            sup.aci_residuals = list(aci.residuals)

            recs = db.query(ReceiptRecord).filter_by(tenant_id=tenant_id, supplier_code=sup.supplier_code).all()
            residuals = [float(r.actual_lead_days - r.promised_lead_days) for r in recs] + [actual_delay]
            cusum = detect_supplier_cusum_drift(sup.supplier_code, residuals)
            sup.cusum_stat = cusum.cusum_stat
            sup.observed_mean_delay = cusum.observed_mean_delay
            cusum_alarm = cusum.alarm

        prop = (
            db.query(DecisionProposalRecord)
            .filter_by(tenant_id=tenant_id, po_number=po.po_number)
            .order_by(DecisionProposalRecord.id.desc())
            .first()
        )
        rl_closed = False
        if prop and prop.realized_reward is None and prop.bandit_context:
            pol = db.query(AutonomyPolicyRecord).filter_by(tenant_id=tenant_id).first()
            if pol:
                bandit = LinUCBBandit.from_state_dict(pol.bandit_state) if (pol.bandit_state and "A" in pol.bandit_state) else LinUCBBandit()
                do_nothing = max(float(prop.plan_json.get("do_nothing_cost_usd", 1000.0)), 100.0)
                direct = float(prop.plan_json.get("direct_action_cost_usd", 0.0))
                reward = max(-1.0, min(1.0, (do_nothing - (direct + realized_so)) / do_nothing))
                bandit.update(prop.bandit_arm_index, prop.bandit_context, reward=reward)
                pol.bandit_state = bandit.to_state_dict()
                prop.realized_reward = round(reward, 4)
                rl_closed = True

        result = {"po_number": po.po_number, "po_status": po.status, "cusum_alarm": cusum_alarm, "rl_closed": rl_closed}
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


@router.post("/v1/signals/email-attachment", tags=["Signals & Decisions"])
async def ingest_email_with_attachment(
    req: EmailWithAttachmentRequest,
    auth: AuthContext = Depends(require_roles("owner", "buyer")),
    db: Session = Depends(get_db),
):
    """Ingest a supplier email plus a base64-encoded PDF / CSV / TXT packing slip or PO confirmation."""
    from .main import EmailIngestRequest, ingest_supplier_email

    try:
        raw_bytes = base64.b64decode(req.attachment_base64)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid base64 attachment.")

    extracted = extract_text_from_attachment(req.attachment_filename, raw_bytes)
    combined = f"{req.email_body.strip()}\n\n[Attachment: {req.attachment_filename}]\n{extracted}".strip()
    if len(combined) < 5:
        raise HTTPException(status_code=400, detail="No readable text found in email body or attachment.")

    res = await ingest_supplier_email(
        EmailIngestRequest(
            sender_email=req.sender_email,
            raw_text=combined,
            idempotency_key=req.idempotency_key,
            connector=req.connector,
            prefer_llm=req.prefer_llm,
        ),
        auth=auth,
        db=db,
    )
    res["attachment_filename"] = req.attachment_filename
    res["attachment_chars_extracted"] = len(extracted)
    return res
