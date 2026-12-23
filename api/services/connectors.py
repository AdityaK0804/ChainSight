"""Connector factory strictly separating mock/sandbox transports from genuine live ERP connectors."""

from __future__ import annotations

from typing import Optional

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

# Process-local Zoho sandbox transport — explicitly isolated from live Zoho credentials/HTTP calls
ZOHO_SANDBOX_TRANSPORT = ZohoSandboxMockTransport()


class ZohoSandboxConnector(ZohoInventoryConnector):
    """Explicitly tagged sandbox connector so logs and outbox rows never masquerade as live Zoho."""

    name = "zoho_inventory_sandbox"

    def __init__(self, transport: Optional[ZohoSandboxMockTransport] = None) -> None:
        super().__init__(
            organization_id="sandbox-org",
            access_token="sandbox-mock-token",
            base_url="https://sandbox.mock.zoho.local/inventory/v1",
            transport=transport or ZOHO_SANDBOX_TRANSPORT,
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

    if mode == "standalone_csv":
        return StandaloneCSVConnector()

    if mode == "zoho_sandbox":
        return ZohoSandboxConnector(transport=ZOHO_SANDBOX_TRANSPORT)

    if mode == "zoho_live":
        if db is None or not tenant_id:
            raise HTTPException(status_code=400, detail="zoho_live requires an authenticated tenant configuration.")
        cfg = db.query(TenantConnectorConfigRecord).filter_by(tenant_id=tenant_id).first()
        if not cfg or not cfg.is_live_mode or not cfg.zoho_org_id or not cfg.zoho_access_token:
            raise HTTPException(
                status_code=422,
                detail=(
                    "Live Zoho Inventory connector is not configured (requires is_live_mode=true, "
                    "zoho_org_id, and zoho_access_token). Refusing to fall back to mock transport."
                ),
            )
        return ZohoInventoryConnector(
            organization_id=cfg.zoho_org_id,
            access_token=cfg.zoho_access_token,
            base_url=cfg.zoho_base_url or "https://www.zohoapis.in/inventory/v1",
            transport=None,  # Strictly real outbound HTTP
        )

    if mode == "generic_webhook":
        if db is None or not tenant_id:
            raise HTTPException(status_code=400, detail="generic_webhook requires tenant configuration.")
        cfg = db.query(TenantConnectorConfigRecord).filter_by(tenant_id=tenant_id).first()
        if not cfg or not cfg.outbound_webhook_url:
            raise HTTPException(
                status_code=422,
                detail="Generic webhook connector requires outbound_webhook_url in /v1/connectors/config.",
            )
        return GenericWebhookConnector(
            webhook_url=cfg.outbound_webhook_url,
            signing_secret=cfg.webhook_signing_secret or "leadlock-webhook-secret",
            transport=None,
        )

    raise HTTPException(status_code=400, detail=f"Unsupported connector mode: {mode}")
