"""Connector factory strictly separating mock/sandbox transports from genuine live ERP connectors."""

from __future__ import annotations

import os
import threading
from typing import Dict, Optional

from fastapi import HTTPException
from sqlalchemy.orm import Session

from leadlock.connectors import (
    BaseERPConnector,
    GenericWebhookConnector,
    StandaloneCSVConnector,
    ZohoInventoryConnector,
    ZohoSandboxMockTransport,
)

from ..models import TenantConnectorConfigRecord

# Per-tenant isolated Zoho sandbox transports — never shared across tenants
_SANDBOX_LOCK = threading.Lock()
_ZOHO_SANDBOX_TRANSPORTS: Dict[str, ZohoSandboxMockTransport] = {}


def get_zoho_sandbox_transport(tenant_id: str) -> ZohoSandboxMockTransport:
    """Return the isolated ZohoSandboxMockTransport instance belonging strictly to `tenant_id`."""
    key = (tenant_id or "").strip()
    if not key:
        raise ValueError("tenant_id is required to resolve an isolated Zoho sandbox transport.")
    with _SANDBOX_LOCK:
        transport = _ZOHO_SANDBOX_TRANSPORTS.get(key)
        if transport is None:
            transport = ZohoSandboxMockTransport(tenant_id=key)
            _ZOHO_SANDBOX_TRANSPORTS[key] = transport
        return transport


def reset_zoho_sandbox_transports() -> None:
    """Clear all in-memory sandbox transports (for test isolation)."""
    with _SANDBOX_LOCK:
        _ZOHO_SANDBOX_TRANSPORTS.clear()


class ZohoSandboxConnector(ZohoInventoryConnector):
    """Explicitly tagged tenant-isolated sandbox connector that never masquerades as live Zoho."""

    name = "zoho_inventory_sandbox"

    def __init__(self, tenant_id: str, transport: Optional[ZohoSandboxMockTransport] = None) -> None:
        tid = (tenant_id or "").strip()
        if not tid:
            raise ValueError("tenant_id is required for ZohoSandboxConnector.")
        super().__init__(
            organization_id=f"sandbox-{tid}",
            access_token="sandbox-mock-token",
            base_url="https://sandbox.mock.zoho.local/inventory/v1",
            transport=transport or get_zoho_sandbox_transport(tid),
            tenant_id=tid,
        )


def resolve_connector(
    mode: str,
    db: Optional[Session] = None,
    tenant_id: Optional[str] = None,
    connector_override: Optional[BaseERPConnector] = None,
) -> BaseERPConnector:
    """Resolve an ERP connector without ever silently falling back from live mode to a mock transport."""
    if connector_override is not None:
        return connector_override

    if os.getenv("LEADLOCK_LOCAL_ACTIONS_ONLY") == "1" and mode in {"zoho_live", "generic_webhook"}:
        raise HTTPException(status_code=403, detail="External ERP writes are disabled on this public deployment.")

    if mode == "standalone_csv":
        return StandaloneCSVConnector()

    if mode == "zoho_sandbox":
        if not tenant_id:
            raise HTTPException(status_code=400, detail="zoho_sandbox requires an authenticated tenant_id.")
        return ZohoSandboxConnector(tenant_id=tenant_id)

    if mode == "zoho_live":
        if db is None or not tenant_id:
            raise HTTPException(status_code=400, detail="zoho_live requires an authenticated tenant configuration.")
        cfg = db.query(TenantConnectorConfigRecord).filter_by(tenant_id=tenant_id).first()
        if not cfg or not cfg.is_live_mode or not cfg.zoho_org_id or (not cfg.zoho_access_token and not cfg.zoho_refresh_token):
            raise HTTPException(
                status_code=422,
                detail=(
                    "Live Zoho Inventory connector is not configured (requires is_live_mode=true, "
                    "zoho_org_id, and zoho_access_token or refresh credentials). Refusing to fall back to mock transport."
                ),
            )

        def _persist_refreshed_token(new_token: str, new_exp) -> None:
            cfg.zoho_access_token = new_token
            cfg.zoho_token_expires_at = new_exp
            db.commit()

        return ZohoInventoryConnector(
            organization_id=cfg.zoho_org_id,
            access_token=cfg.zoho_access_token,
            base_url=cfg.zoho_base_url or "https://www.zohoapis.in/inventory/v1",
            transport=None,  # Strictly real outbound HTTP
            tenant_id=tenant_id,
            refresh_token=cfg.zoho_refresh_token or "",
            client_id=cfg.zoho_client_id or "",
            client_secret=cfg.zoho_client_secret or "",
            accounts_url=cfg.zoho_accounts_url or "https://accounts.zoho.in",
            token_expires_at=cfg.zoho_token_expires_at,
            item_id_map=dict(cfg.zoho_item_id_map or {}),
            warehouse_id_map=dict(cfg.zoho_warehouse_id_map or {}),
            vendor_id_map=dict(cfg.zoho_vendor_id_map or {}),
            on_token_refreshed=_persist_refreshed_token,
        )

    if mode == "generic_webhook":
        if db is None or not tenant_id:
            raise HTTPException(status_code=400, detail="generic_webhook requires tenant configuration.")
        cfg = db.query(TenantConnectorConfigRecord).filter_by(tenant_id=tenant_id).first()
        secret = (cfg.webhook_signing_secret or "").strip() if cfg else ""
        if not cfg or not cfg.outbound_webhook_url or not secret or secret == "leadlock-webhook-secret":
            raise HTTPException(
                status_code=422,
                detail=(
                    "Generic webhook connector requires outbound_webhook_url and a unique non-default "
                    "webhook_signing_secret in /v1/connectors/config."
                ),
            )
        return GenericWebhookConnector(
            webhook_url=cfg.outbound_webhook_url,
            signing_secret=secret,
            transport=None,
        )

    raise HTTPException(status_code=400, detail=f"Unsupported connector mode: {mode}")
