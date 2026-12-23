"""Typed Pydantic v2 request/response schemas shared across Leadlock API routers."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field

ConnectorMode = Literal["standalone_csv", "zoho_sandbox", "zoho_live", "generic_webhook"]


class SignupRequest(BaseModel):
    email: str = Field(..., min_length=5)
    password: str = Field(..., min_length=8)
    full_name: str = Field(..., min_length=1, max_length=120)
    workspace_name: str = Field(..., min_length=1, max_length=120)


class LoginRequest(BaseModel):
    email: str
    password: str


class AddMemberRequest(BaseModel):
    email: str = Field(..., min_length=5)
    password: str = Field(..., min_length=8)
    full_name: str = Field(..., min_length=1, max_length=120)
    role: Literal["owner", "buyer", "viewer"] = "buyer"


class CreateAPIKeyRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    role: Literal["owner", "buyer", "viewer"] = "buyer"


class LinkDynamicAccountRequest(BaseModel):
    dynamic_token: str = Field(..., min_length=10)


class SupplierUpsertRequest(BaseModel):
    supplier_code: str = Field(..., min_length=1, max_length=64)
    name: str = Field(..., min_length=1, max_length=200)
    country: str = Field(..., min_length=1, max_length=100)
    contact_email: str = ""
    quoted_lead_time_days: int = Field(default=10, ge=1, le=365)


class SKUUpsertRequest(BaseModel):
    sku: str = Field(..., min_length=1, max_length=64)
    name: str = Field(..., min_length=1, max_length=200)
    category: str = Field(default="General", max_length=100)
    primary_supplier_code: str = Field(..., min_length=1, max_length=64)
    current_stock: int = Field(default=0, ge=0)
    reorder_point: int = Field(default=50, ge=0)
    unit_cost: float = Field(default=20.0, gt=0)
    stockout_cost_per_unit: float = Field(default=55.0, gt=0)
    daily_demand: float = Field(default=8.0, ge=0)
    warehouse_balances: Dict[str, int] = Field(default_factory=dict)
    backup_suppliers: List[Dict[str, Any]] = Field(default_factory=list)


class OrderUpsertRequest(BaseModel):
    po_number: str = Field(..., min_length=2, max_length=64)
    sku: str = Field(..., min_length=1, max_length=64)
    supplier_code: str = Field(..., min_length=1, max_length=64)
    target_warehouse: str = "WH-A"
    shipping_mode: str = Field(default="Standard Class", max_length=64)
    quantity: int = Field(..., gt=0)
    unit_price: float = Field(..., gt=0)
    scheduled_days: int = Field(default=10, ge=1, le=365)
    eta_days_from_now: int = Field(default=7, ge=-60, le=365)
    status: Literal["open", "confirmed", "in_transit", "delayed", "delivered", "cancelled"] = "open"
    order_placed_at: Optional[datetime] = None


class EmailIngestRequest(BaseModel):
    sender_email: str = "ops@supplier.example"
    raw_text: str = Field(..., min_length=5)
    idempotency_key: Optional[str] = None
    connector: ConnectorMode = "standalone_csv"
    prefer_llm: bool = True


class EmailWithAttachmentRequest(BaseModel):
    sender_email: str = "ops@supplier.example"
    email_body: str = ""
    attachment_filename: str = Field(..., min_length=3)
    attachment_base64: str = Field(..., min_length=4)
    idempotency_key: Optional[str] = None
    connector: ConnectorMode = "standalone_csv"
    prefer_llm: bool = True


class ProposalDecisionRequest(BaseModel):
    decision: Literal["approved", "rejected"]
    edited_transfer_qty: Optional[int] = None
    edited_split_qty: Optional[int] = None
    edited_expedite: Optional[bool] = None
    expected_plan_version: Optional[int] = None
    expected_approval_signature: Optional[str] = None
    confirm_price_change: bool = False
    connector: ConnectorMode = "standalone_csv"


class ReceiptRecordRequest(BaseModel):
    po_number: str
    quantity_received: int = Field(..., gt=0)
    actual_lead_days: float = Field(..., gt=0)
    realized_stockout_cost_usd: float = Field(default=0.0, ge=0.0)
    receipt_idempotency_key: Optional[str] = Field(default=None, max_length=128)
    received_at: Optional[datetime] = None
    is_final_receipt: bool = False


class PolicyUpdateRequest(BaseModel):
    auto_execute_enabled: Optional[bool] = None
    max_auto_transfer_cost_usd: Optional[float] = Field(default=None, ge=0.0)
    max_auto_transfer_units: Optional[int] = Field(default=None, ge=0)
    min_signal_confidence: Optional[float] = Field(default=None, ge=0.5, le=0.99)
    min_data_health_score: Optional[float] = Field(default=None, ge=0.0, le=100.0)
    budget_cap_usd: Optional[float] = Field(default=None, ge=100.0)


class CSVSyncRequest(BaseModel):
    csv_text: str


class ConnectorConfigUpdateRequest(BaseModel):
    connector_type: Literal["standalone_csv", "zoho_inventory", "generic_webhook"]
    zoho_org_id: Optional[str] = None
    zoho_base_url: Optional[str] = None
    zoho_access_token: Optional[str] = None
    outbound_webhook_url: Optional[str] = None
    webhook_signing_secret: Optional[str] = Field(default=None, min_length=8)
    is_live_mode: Optional[bool] = None
