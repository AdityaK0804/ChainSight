"""Leadlock Operational Mirror, Durable Execution Outbox, & Immutable Audit Ledger ORM Models."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, Float, Integer, JSON, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .database import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _new_uuid() -> str:
    return uuid.uuid4().hex


class WorkspaceRecord(Base):
    __tablename__ = "ll_workspaces"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class UserAccountRecord(Base):
    __tablename__ = "ll_users"
    __table_args__ = (
        UniqueConstraint("external_provider", "external_sub", name="uq_user_external_identity"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    email: Mapped[str] = mapped_column(String(200), unique=True, index=True)
    full_name: Mapped[str] = mapped_column(String(200), default="")
    password_hash: Mapped[str] = mapped_column(String(256), default="")
    email_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    external_provider: Mapped[str | None] = mapped_column(String(40), nullable=True)
    external_sub: Mapped[str | None] = mapped_column(String(200), nullable=True, index=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True)
    role: Mapped[str] = mapped_column(String(20), default="owner")  # owner | buyer | viewer
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class TenantAPIKeyRecord(Base):
    __tablename__ = "ll_api_keys"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True)
    name: Mapped[str] = mapped_column(String(120))
    key_prefix: Mapped[str] = mapped_column(String(20))
    key_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    role: Mapped[str] = mapped_column(String(20), default="buyer")
    is_revoked: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SupplierRecord(Base):
    __tablename__ = "ll_suppliers"
    __table_args__ = (UniqueConstraint("tenant_id", "supplier_code", name="uq_tenant_supplier"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(String(64), default="default", index=True)
    supplier_code: Mapped[str] = mapped_column(String(64), index=True)
    name: Mapped[str] = mapped_column(String(200))
    country: Mapped[str] = mapped_column(String(100))
    contact_email: Mapped[str] = mapped_column(String(200), default="")
    quoted_lead_time_days: Mapped[int] = mapped_column(Integer, default=10)
    observed_late_rate: Mapped[float] = mapped_column(Float, default=0.20)
    observed_mean_delay: Mapped[float] = mapped_column(Float, default=1.0)
    aci_alpha_t: Mapped[float] = mapped_column(Float, default=0.10)
    aci_residuals: Mapped[list] = mapped_column(JSON, default=list)
    cusum_stat: Mapped[float] = mapped_column(Float, default=0.0)
    rejections_count: Mapped[int] = mapped_column(Integer, default=0)


class SKURecord(Base):
    __tablename__ = "ll_skus"
    __table_args__ = (UniqueConstraint("tenant_id", "sku", name="uq_tenant_sku"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(String(64), default="default", index=True)
    sku: Mapped[str] = mapped_column(String(64), index=True)
    name: Mapped[str] = mapped_column(String(200))
    category: Mapped[str] = mapped_column(String(100), default="General")
    primary_supplier_code: Mapped[str] = mapped_column(String(64))
    current_stock: Mapped[int] = mapped_column(Integer, default=0)
    reorder_point: Mapped[int] = mapped_column(Integer, default=50)
    unit_cost: Mapped[float] = mapped_column(Float, default=20.0)
    stockout_cost_per_unit: Mapped[float] = mapped_column(Float, default=55.0)
    daily_demand: Mapped[float] = mapped_column(Float, default=8.0)
    warehouse_balances: Mapped[dict] = mapped_column(JSON, default=dict)
    backup_suppliers: Mapped[list] = mapped_column(JSON, default=list)


class PurchaseOrderRecord(Base):
    __tablename__ = "ll_purchase_orders"
    __table_args__ = (UniqueConstraint("tenant_id", "po_number", name="uq_tenant_po"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(String(64), default="default", index=True)
    po_number: Mapped[str] = mapped_column(String(64), index=True)
    sku: Mapped[str] = mapped_column(String(64), index=True)
    supplier_code: Mapped[str] = mapped_column(String(64))
    target_warehouse: Mapped[str] = mapped_column(String(100), default="WH-A")
    shipping_mode: Mapped[str] = mapped_column(String(64), default="Standard Class")
    quantity: Mapped[int] = mapped_column(Integer)
    received_quantity: Mapped[int] = mapped_column(Integer, default=0)
    unit_price: Mapped[float] = mapped_column(Float)
    scheduled_days: Mapped[int] = mapped_column(Integer, default=10)
    eta_days_from_now: Mapped[int] = mapped_column(Integer, default=7)
    expected_arrival_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    parent_po_number: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    source_proposal_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    status: Mapped[str] = mapped_column(String(32), default="open")
    # Persisted exact forecast metadata & raw quantiles for auditability and exact ACI updates
    conformal_p90_delay: Mapped[float] = mapped_column(Float, default=0.0)
    late_probability: Mapped[float] = mapped_column(Float, default=0.0)
    predicted_raw_q90_delay: Mapped[float | None] = mapped_column(Float, nullable=True)
    predicted_conformal_margin: Mapped[float | None] = mapped_column(Float, nullable=True)
    predicted_p90_bound: Mapped[float | None] = mapped_column(Float, nullable=True)
    forecast_model_version: Mapped[str] = mapped_column(String(80), default="")
    forecast_schema_version: Mapped[str] = mapped_column(String(40), default="")
    forecast_predicted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    feedback_closed: Mapped[bool] = mapped_column(Boolean, default=False)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    order_placed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class POForecastVersionRecord(Base):
    """Append-only versioned forecasts per PO: v1 order-placement bound is frozen for ACI; rescores are versioned separately."""

    __tablename__ = "ll_po_forecast_versions"
    __table_args__ = (UniqueConstraint("tenant_id", "po_number", "version", name="uq_tenant_po_fc_ver"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True)
    po_number: Mapped[str] = mapped_column(String(64), index=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    source: Mapped[str] = mapped_column(String(48), default="order_placement")  # order_placement | supplier_email_rescore
    is_aci_baseline_frozen: Mapped[bool] = mapped_column(Boolean, default=False)
    raw_q90_delay: Mapped[float] = mapped_column(Float)
    conformal_margin: Mapped[float] = mapped_column(Float)
    p90_bound: Mapped[float] = mapped_column(Float)
    late_probability: Mapped[float] = mapped_column(Float)
    model_version: Mapped[str] = mapped_column(String(80), default="")
    feature_schema_version: Mapped[str] = mapped_column(String(40), default="")
    predicted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class ReceiptRecord(Base):
    __tablename__ = "ll_receipts"
    __table_args__ = (UniqueConstraint("tenant_id", "receipt_idempotency_key", name="uq_tenant_receipt_idem"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(String(64), default="default", index=True)
    receipt_idempotency_key: Mapped[str] = mapped_column(String(128), default=_new_uuid)
    po_number: Mapped[str] = mapped_column(String(64), index=True)
    supplier_code: Mapped[str] = mapped_column(String(64), index=True)
    sku: Mapped[str] = mapped_column(String(64))
    quantity_received: Mapped[int] = mapped_column(Integer)
    promised_lead_days: Mapped[float] = mapped_column(Float)
    actual_lead_days: Mapped[float] = mapped_column(Float)
    realized_stockout_cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, index=True)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class InboundSignalRecord(Base):
    __tablename__ = "ll_inbound_signals"
    __table_args__ = (UniqueConstraint("tenant_id", "idempotency_key", name="uq_signal_idempotency"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(String(64), default="default", index=True)
    idempotency_key: Mapped[str] = mapped_column(String(128))
    sender_email: Mapped[str] = mapped_column(String(200), default="")
    raw_text: Mapped[str] = mapped_column(Text)
    parsed_json: Mapped[dict] = mapped_column(JSON, default=dict)
    po_number: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    extraction_confidence: Mapped[float] = mapped_column(Float, default=0.0)
    parser_backend: Mapped[str] = mapped_column(String(32), default="deterministic_nlp")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class DecisionProposalRecord(Base):
    __tablename__ = "ll_decision_proposals"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(String(64), default="default", index=True)
    signal_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    po_number: Mapped[str] = mapped_column(String(64), index=True)
    sku: Mapped[str] = mapped_column(String(64))
    supplier_code: Mapped[str] = mapped_column(String(64))
    bandit_arm_index: Mapped[int] = mapped_column(Integer, default=1)
    bandit_arm_name: Mapped[str] = mapped_column(String(32), default="balanced")
    bandit_context: Mapped[list] = mapped_column(JSON, default=list)
    plan_version: Mapped[int] = mapped_column(Integer, default=1)
    plan_json: Mapped[dict] = mapped_column(JSON, default=dict)
    input_snapshot_json: Mapped[dict] = mapped_column(JSON, default=dict)
    critic_verdict: Mapped[str] = mapped_column(String(32), default="VERIFIED")
    critic_trace: Mapped[list] = mapped_column(JSON, default=list)
    policy_tier: Mapped[str] = mapped_column(String(32), default="TIER_1_APPROVAL")
    policy_reasons: Mapped[list] = mapped_column(JSON, default=list)
    action_permissions: Mapped[dict] = mapped_column(JSON, default=dict)
    approval_signature: Mapped[str] = mapped_column(String(64), default="")
    approved_plan_signature: Mapped[str] = mapped_column(String(64), default="")
    # States: blocked | pending_approval | auto_executed | processing | approved | execution_failed | rejected | rolling_back | rolled_back
    status: Mapped[str] = mapped_column(String(32), default="pending_approval")
    execution_status: Mapped[str] = mapped_column(String(32), default="not_started")
    processing_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    processing_lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    edited_by_human: Mapped[bool] = mapped_column(Boolean, default=False)
    erp_writeback_log: Mapped[list] = mapped_column(JSON, default=list)
    expected_savings_usd: Mapped[float] = mapped_column(Float, default=0.0)
    realized_reward: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class ExecutionOutboxRecord(Base):
    """Durable transactional outbox with atomic CAS lease & fencing token for single local finalization."""

    __tablename__ = "ll_execution_outbox"
    __table_args__ = (UniqueConstraint("tenant_id", "idempotency_key", name="uq_outbox_tenant_idem"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True)
    proposal_id: Mapped[int] = mapped_column(Integer, index=True)
    action_type: Mapped[str] = mapped_column(String(48))  # warehouse_transfer | split_po | update_eta | rollback_transfer
    connector_mode: Mapped[str] = mapped_column(String(48))
    idempotency_key: Mapped[str] = mapped_column(String(128))
    payload_json: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(32), default="pending")  # pending | in_flight | succeeded | failed_retryable | dead_letter
    lease_token: Mapped[str | None] = mapped_column(String(64), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    mirror_applied: Mapped[bool] = mapped_column(Boolean, default=False)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=5)
    external_reference_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class DecisionTraceRecord(Base):
    """Immutable append-only provenance trace linking inputs, model version, constraints, approvals, and ERP outcomes."""

    __tablename__ = "ll_decision_traces"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True)
    proposal_id: Mapped[int] = mapped_column(Integer, index=True)
    stage: Mapped[str] = mapped_column(String(48))  # proposal_created | revalidation | approval | rejection | execution | rollback | receipt_feedback
    actor_email: Mapped[str] = mapped_column(String(200), default="system")
    model_version: Mapped[str] = mapped_column(String(80), default="")
    feature_schema_version: Mapped[str] = mapped_column(String(40), default="")
    input_snapshot_json: Mapped[dict] = mapped_column(JSON, default=dict)
    constraints_snapshot_json: Mapped[dict] = mapped_column(JSON, default=dict)
    proposal_snapshot_json: Mapped[dict] = mapped_column(JSON, default=dict)
    approval_snapshot_json: Mapped[dict] = mapped_column(JSON, default=dict)
    erp_result_json: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class AutonomyPolicyRecord(Base):
    __tablename__ = "ll_autonomy_policies"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(String(64), unique=True, default="default", index=True)
    auto_execute_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    max_auto_transfer_cost_usd: Mapped[float] = mapped_column(Float, default=500.0)
    max_auto_transfer_units: Mapped[int] = mapped_column(Integer, default=100)
    min_signal_confidence: Mapped[float] = mapped_column(Float, default=0.85)
    min_data_health_score: Mapped[float] = mapped_column(Float, default=60.0)
    budget_cap_usd: Mapped[float] = mapped_column(Float, default=5000.0)
    bandit_state: Mapped[dict] = mapped_column(JSON, default=dict)


class TenantConnectorConfigRecord(Base):
    __tablename__ = "ll_connector_configs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    connector_type: Mapped[str] = mapped_column(String(32), default="standalone_csv")
    zoho_org_id: Mapped[str] = mapped_column(String(100), default="")
    zoho_base_url: Mapped[str] = mapped_column(String(200), default="https://www.zohoapis.in/inventory/v1")
    zoho_access_token: Mapped[str] = mapped_column(String(512), default="")
    zoho_refresh_token: Mapped[str] = mapped_column(String(512), default="")
    zoho_client_id: Mapped[str] = mapped_column(String(200), default="")
    zoho_client_secret: Mapped[str] = mapped_column(String(256), default="")
    zoho_accounts_url: Mapped[str] = mapped_column(String(200), default="https://accounts.zoho.in")
    zoho_token_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    zoho_item_id_map: Mapped[dict] = mapped_column(JSON, default=dict)
    zoho_warehouse_id_map: Mapped[dict] = mapped_column(JSON, default=dict)
    zoho_vendor_id_map: Mapped[dict] = mapped_column(JSON, default=dict)
    outbound_webhook_url: Mapped[str] = mapped_column(String(300), default="")
    # Empty by default: inbound/outbound webhooks stay disabled until the workspace configures a unique secret.
    webhook_signing_secret: Mapped[str] = mapped_column(String(128), default="")
    is_live_mode: Mapped[bool] = mapped_column(Boolean, default=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class InboundWebhookRecord(Base):
    __tablename__ = "ll_inbound_webhooks"
    __table_args__ = (UniqueConstraint("tenant_id", "idempotency_key", name="uq_erp_webhook_idem"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True)
    connector: Mapped[str] = mapped_column(String(40))
    event_type: Mapped[str] = mapped_column(String(64))
    idempotency_key: Mapped[str] = mapped_column(String(128))
    payload_json: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(32), default="processed")
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
