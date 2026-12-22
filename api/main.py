"""Leadlock Async FastAPI Control Plane — Multi-Tenant, RBAC-Protected, Frontend-Ready.

Authentication (100% Free):
    - Built-in Email/Password JWT (`POST /v1/auth/signup`, `/v1/auth/login`)
    - Dynamic.xyz Google/Social RS256 JWKS JWT (set `DYNAMIC_ENVIRONMENT_ID`)
    - Scoped Tenant API Keys (`X-API-Key: ll_live_...`, SHA-256 hashed)

RBAC Roles:
    - viewer: Read-only dashboard, suppliers, SKUs, POs, signals, proposals, audit & graph
    - buyer:  Everything viewer can do + ingest supplier emails, CRUD ops records, Approve/Edit/Reject/Rollback
    - owner:  Everything buyer can do + Autonomy Policy guardrails, ERP connector config, team & API keys
"""

from __future__ import annotations

import asyncio
import os
import uuid
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import date, timedelta
from typing import Any, Dict, List, Literal, Optional

from fastapi import Depends, FastAPI, HTTPException, Query, status
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from leadlock.connectors import StandaloneCSVConnector, ZohoInventoryConnector, ZohoSandboxMockTransport
from leadlock.drift import audit_master_data, detect_supplier_cusum_drift
from leadlock.feedback import LinUCBBandit
from leadlock.forecast import ConformalDelayForecaster, OnlineACIState
from leadlock.graph import SupplyChainGraph
from leadlock.optimizer import MitigationRequest, RUST_KERNEL_AVAILABLE, optimize_with_self_healing_critic
from leadlock.parser import parse_supplier_email
from leadlock.policy import AutonomyPolicyConfig, evaluate_policy_gate

from .auth import (
    AuthContext,
    VALID_ROLES,
    generate_api_key,
    get_auth_context,
    get_dynamic_jwks_url,
    hash_password,
    issue_access_token,
    require_roles,
    verify_password,
)
from .database import get_db, init_db
from .models import (
    AutonomyPolicyRecord,
    DecisionProposalRecord,
    InboundSignalRecord,
    PurchaseOrderRecord,
    ReceiptRecord,
    SKURecord,
    SupplierRecord,
    TenantAPIKeyRecord,
    UserAccountRecord,
    WorkspaceRecord,
)

_FORECASTER: Optional[ConformalDelayForecaster] = None
_ZOHO_SANDBOX = ZohoSandboxMockTransport()


def get_forecaster() -> ConformalDelayForecaster:
    global _FORECASTER
    if _FORECASTER is None:
        _FORECASTER = ConformalDelayForecaster.load_or_train()
    return _FORECASTER


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


app = FastAPI(
    title="Leadlock — Neuro-Symbolic Supply-Chain Decision Engine",
    version="0.2.0",
    description=(
        "Multi-tenant Promise-to-Receipt decision layer sitting on top of Zoho/Odoo/SAP or standalone CSVs. "
        "Supports Email/Password JWT, Dynamic.xyz Google OAuth JWKS, Scoped Tenant API Keys, RBAC, "
        "180k DataCo + 10.3k SCMS Conformal ML, SciPy HiGHS MILP, compiled Rust PyO3 Critic, and LinUCB RL."
    ),
    lifespan=lifespan,
)

cors_origins = [
    o.strip()
    for o in os.getenv("LEADLOCK_CORS_ORIGINS", "http://localhost:3000,http://localhost:5173,http://127.0.0.1:3000").split(",")
    if o.strip()
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

from .webhooks import router as webhooks_router  # noqa: E402

app.include_router(webhooks_router)


# ── Pydantic Request Schemas ─────────────────────────────────────────────────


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


class SupplierUpsertRequest(BaseModel):
    supplier_code: str = Field(..., min_length=1, max_length=64)
    name: str = Field(..., min_length=1, max_length=200)
    country: str = Field(..., min_length=1, max_length=100)
    contact_email: str = ""
    quoted_lead_time_days: int = Field(default=10, ge=1, le=365)


class SKUUpsertRequest(BaseModel):
    sku: str = Field(..., min_length=1, max_length=64)
    name: str = Field(..., min_length=1, max_length=200)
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
    quantity: int = Field(..., gt=0)
    unit_price: float = Field(..., gt=0)
    scheduled_days: int = Field(default=10, ge=1, le=365)
    eta_days_from_now: int = Field(default=7, ge=-60, le=365)
    status: Literal["open", "confirmed", "in_transit", "delayed", "delivered", "cancelled"] = "open"


class EmailIngestRequest(BaseModel):
    sender_email: str = "ops@supplier.example"
    raw_text: str = Field(..., min_length=5)
    idempotency_key: Optional[str] = None
    connector: Literal["standalone_csv", "zoho_sandbox"] = "standalone_csv"
    prefer_llm: bool = True


class ProposalDecisionRequest(BaseModel):
    decision: Literal["approved", "rejected"]
    edited_transfer_qty: Optional[int] = Field(default=None, ge=0)
    edited_split_qty: Optional[int] = Field(default=None, ge=0)
    edited_expedite: Optional[bool] = None
    connector: Literal["standalone_csv", "zoho_sandbox"] = "standalone_csv"


class ReceiptRecordRequest(BaseModel):
    po_number: str
    quantity_received: int = Field(..., gt=0)
    actual_lead_days: float = Field(..., gt=0)
    realized_stockout_cost_usd: float = Field(default=0.0, ge=0.0)


class PolicyUpdateRequest(BaseModel):
    auto_execute_enabled: Optional[bool] = None
    max_auto_transfer_cost_usd: Optional[float] = Field(default=None, ge=0.0)
    max_auto_transfer_units: Optional[int] = Field(default=None, ge=0)
    min_signal_confidence: Optional[float] = Field(default=None, ge=0.5, le=0.99)
    min_data_health_score: Optional[float] = Field(default=None, ge=0.0, le=100.0)
    budget_cap_usd: Optional[float] = Field(default=None, ge=100.0)


class CSVSyncRequest(BaseModel):
    csv_text: str


# ── Helpers ──────────────────────────────────────────────────────────────────


def _get_or_create_policy(db: Session, tenant_id: str) -> AutonomyPolicyRecord:
    pol = db.query(AutonomyPolicyRecord).filter_by(tenant_id=tenant_id).first()
    if pol is None:
        bandit = LinUCBBandit()
        pol = AutonomyPolicyRecord(tenant_id=tenant_id, bandit_state=bandit.to_state_dict())
        db.add(pol)
        db.commit()
        db.refresh(pol)
    return pol


def _load_bandit(pol: AutonomyPolicyRecord) -> LinUCBBandit:
    if pol.bandit_state and "A" in pol.bandit_state:
        return LinUCBBandit.from_state_dict(pol.bandit_state)
    return LinUCBBandit()


def _connector_for(mode: str):
    if mode == "zoho_sandbox":
        return ZohoInventoryConnector(transport=_ZOHO_SANDBOX)
    return StandaloneCSVConnector()


def _compute_tenant_health(db: Session, tenant_id: str):
    sups = db.query(SupplierRecord).filter_by(tenant_id=tenant_id).all()
    skus = db.query(SKURecord).filter_by(tenant_id=tenant_id).all()
    receipts = db.query(ReceiptRecord).filter_by(tenant_id=tenant_id).order_by(ReceiptRecord.id.asc()).all()

    by_sup: Dict[str, List[float]] = {}
    for r in receipts:
        by_sup.setdefault(r.supplier_code, []).append(float(r.actual_lead_days))

    sup_dicts = [{"id": s.supplier_code, "name": s.name, "lead_time_days": s.quoted_lead_time_days} for s in sups]
    sku_dicts = [
        {
            "sku": k.sku,
            "current_stock": k.current_stock,
            "unit_cost": k.unit_cost,
            "daily_demand": k.daily_demand,
            "warehouse_balances": k.warehouse_balances or {},
            "backup_suppliers": k.backup_suppliers or [],
        }
        for k in skus
    ]
    return audit_master_data(sup_dicts, sku_dicts, by_sup)


def _serialize_supplier(s: SupplierRecord) -> Dict[str, Any]:
    return {
        "id": s.id,
        "supplier_code": s.supplier_code,
        "name": s.name,
        "country": s.country,
        "contact_email": s.contact_email,
        "quoted_lead_time_days": s.quoted_lead_time_days,
        "observed_late_rate": s.observed_late_rate,
        "observed_mean_delay": s.observed_mean_delay,
        "aci_alpha_t": s.aci_alpha_t,
        "cusum_stat": s.cusum_stat,
        "rejections_count": s.rejections_count,
    }


def _serialize_sku(k: SKURecord) -> Dict[str, Any]:
    return {
        "id": k.id,
        "sku": k.sku,
        "name": k.name,
        "primary_supplier_code": k.primary_supplier_code,
        "current_stock": k.current_stock,
        "reorder_point": k.reorder_point,
        "unit_cost": k.unit_cost,
        "stockout_cost_per_unit": k.stockout_cost_per_unit,
        "daily_demand": k.daily_demand,
        "warehouse_balances": k.warehouse_balances or {},
        "backup_suppliers": k.backup_suppliers or [],
    }


def _serialize_order(o: PurchaseOrderRecord) -> Dict[str, Any]:
    return {
        "id": o.id,
        "po_number": o.po_number,
        "sku": o.sku,
        "supplier_code": o.supplier_code,
        "target_warehouse": o.target_warehouse,
        "quantity": o.quantity,
        "received_quantity": o.received_quantity,
        "remaining_quantity": max(0, o.quantity - o.received_quantity),
        "unit_price": o.unit_price,
        "scheduled_days": o.scheduled_days,
        "eta_days_from_now": o.eta_days_from_now,
        "status": o.status,
        "conformal_p90_delay": o.conformal_p90_delay,
        "late_probability": o.late_probability,
    }


# ── Public Health & Auth Routes ──────────────────────────────────────────────


@app.get("/health", tags=["System"])
async def health(db: Session = Depends(get_db)):
    forecaster = get_forecaster()
    return {
        "status": "ready",
        "service": "leadlock-api",
        "version": "0.2.0",
        "rust_pyo3_kernel": RUST_KERNEL_AVAILABLE,
        "dataco_model_loaded": forecaster is not None,
        "dynamic_xyz_configured": get_dynamic_jwks_url() is not None,
        "db_connected": db.bind is not None,
    }


@app.post("/v1/auth/signup", status_code=201, tags=["Auth & Team"])
async def signup(req: SignupRequest, db: Session = Depends(get_db)):
    """Create a brand-new isolated tenant workspace + owner account and return a JWT."""
    email = req.email.strip().lower()
    if db.query(UserAccountRecord).filter_by(email=email).first():
        raise HTTPException(status_code=409, detail="Email already registered.")

    tenant_id = f"ws-{uuid.uuid4().hex[:10]}"
    ws = WorkspaceRecord(tenant_id=tenant_id, name=req.workspace_name.strip())
    user = UserAccountRecord(
        email=email,
        full_name=req.full_name.strip(),
        password_hash=hash_password(req.password),
        tenant_id=tenant_id,
        role="owner",
    )
    db.add(ws)
    db.add(user)
    db.commit()
    db.refresh(user)
    _get_or_create_policy(db, tenant_id)

    return {
        "access_token": issue_access_token(user),
        "token_type": "bearer",
        "user": {
            "id": user.id,
            "email": user.email,
            "full_name": user.full_name,
            "tenant_id": user.tenant_id,
            "workspace_name": ws.name,
            "role": user.role,
        },
    }


@app.post("/v1/auth/login", tags=["Auth & Team"])
async def login(req: LoginRequest, db: Session = Depends(get_db)):
    email = req.email.strip().lower()
    user = db.query(UserAccountRecord).filter_by(email=email, is_active=True).first()
    if not user or not user.password_hash or not verify_password(req.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Invalid email or password.")
    ws = db.query(WorkspaceRecord).filter_by(tenant_id=user.tenant_id).first()
    return {
        "access_token": issue_access_token(user),
        "token_type": "bearer",
        "user": {
            "id": user.id,
            "email": user.email,
            "full_name": user.full_name,
            "tenant_id": user.tenant_id,
            "workspace_name": ws.name if ws else user.tenant_id,
            "role": user.role,
        },
    }


@app.get("/v1/auth/me", tags=["Auth & Team"])
async def auth_me(auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)):
    ws = db.query(WorkspaceRecord).filter_by(tenant_id=auth.tenant_id).first()
    return {
        "tenant_id": auth.tenant_id,
        "workspace_name": ws.name if ws else auth.tenant_id,
        "email": auth.email,
        "role": auth.role,
        "auth_method": auth.auth_method,
    }


@app.post("/v1/auth/members", status_code=201, tags=["Auth & Team"])
async def add_workspace_member(
    req: AddMemberRequest,
    auth: AuthContext = Depends(require_roles("owner")),
    db: Session = Depends(get_db),
):
    """Owner-only: add a buyer or viewer teammate to the active workspace."""
    email = req.email.strip().lower()
    if db.query(UserAccountRecord).filter_by(email=email).first():
        raise HTTPException(status_code=409, detail="Email already registered.")
    member = UserAccountRecord(
        email=email,
        full_name=req.full_name.strip(),
        password_hash=hash_password(req.password),
        tenant_id=auth.tenant_id,
        role=req.role,
    )
    db.add(member)
    db.commit()
    db.refresh(member)
    return {"id": member.id, "email": member.email, "role": member.role, "tenant_id": member.tenant_id}


@app.get("/v1/auth/members", tags=["Auth & Team"])
async def list_workspace_members(
    auth: AuthContext = Depends(require_roles("owner")),
    db: Session = Depends(get_db),
):
    rows = db.query(UserAccountRecord).filter_by(tenant_id=auth.tenant_id).all()
    return {
        "count": len(rows),
        "members": [{"id": u.id, "email": u.email, "full_name": u.full_name, "role": u.role} for u in rows],
    }


@app.post("/v1/auth/api-keys", status_code=201, tags=["Auth & Team"])
async def create_api_key(
    req: CreateAPIKeyRequest,
    auth: AuthContext = Depends(require_roles("owner")),
    db: Session = Depends(get_db),
):
    """Owner-only: issue a scoped X-API-Key (plaintext returned ONCE; only SHA-256 stored)."""
    plaintext, prefix, digest = generate_api_key()
    row = TenantAPIKeyRecord(
        tenant_id=auth.tenant_id,
        name=req.name.strip(),
        key_prefix=prefix,
        key_hash=digest,
        role=req.role,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return {
        "id": row.id,
        "name": row.name,
        "role": row.role,
        "key_prefix": row.key_prefix,
        "api_key": plaintext,
        "notice": "Save this API key now — it will never be shown again.",
    }


@app.get("/v1/auth/api-keys", tags=["Auth & Team"])
async def list_api_keys(
    auth: AuthContext = Depends(require_roles("owner")),
    db: Session = Depends(get_db),
):
    rows = db.query(TenantAPIKeyRecord).filter_by(tenant_id=auth.tenant_id).order_by(TenantAPIKeyRecord.id.desc()).all()
    return {
        "count": len(rows),
        "api_keys": [
            {
                "id": k.id,
                "name": k.name,
                "key_prefix": k.key_prefix,
                "role": k.role,
                "is_revoked": k.is_revoked,
                "last_used_at": k.last_used_at.isoformat() if k.last_used_at else None,
            }
            for k in rows
        ],
    }


@app.delete("/v1/auth/api-keys/{key_id}", tags=["Auth & Team"])
async def revoke_api_key(
    key_id: int,
    auth: AuthContext = Depends(require_roles("owner")),
    db: Session = Depends(get_db),
):
    row = db.query(TenantAPIKeyRecord).filter_by(id=key_id, tenant_id=auth.tenant_id).first()
    if not row:
        raise HTTPException(status_code=404, detail="API key not found.")
    row.is_revoked = True
    db.commit()
    return {"revoked": True, "id": row.id}


# ── Dashboard Summary & Demo Seeder ──────────────────────────────────────────


@app.get("/v1/dashboard/summary", tags=["Dashboard"])
def dashboard_summary(
    auth: AuthContext = Depends(require_roles("owner", "buyer", "viewer")),
    db: Session = Depends(get_db),
):
    """Single KPI payload for your frontend dashboard."""
    tid = auth.tenant_id
    skus = db.query(SKURecord).filter_by(tenant_id=tid).all()
    orders = db.query(PurchaseOrderRecord).filter_by(tenant_id=tid).all()
    props = db.query(DecisionProposalRecord).filter_by(tenant_id=tid).order_by(DecisionProposalRecord.id.desc()).all()
    pol = _get_or_create_policy(db, tid)
    health_rep = _compute_tenant_health(db, tid)

    low_stock = sum(1 for k in skus if k.current_stock <= k.reorder_point)
    open_pos = sum(1 for o in orders if o.status not in ("delivered", "cancelled"))
    pending_props = [p for p in props if p.status == "pending_approval"]
    auto_exec = [p for p in props if p.status == "auto_executed"]
    approved_props = [p for p in props if p.status in ("approved", "auto_executed")]
    total_savings = round(sum(float(p.expected_savings_usd or 0.0) for p in approved_props), 2)
    drift_alerts = [asdict(i) for i in health_rep.issues if i.code in ("SUPPLIER_DRIFT", "STALE_LEAD_TIME")]

    return {
        "tenant_id": tid,
        "kpis": {
            "total_skus": len(skus),
            "low_stock_skus": low_stock,
            "open_pos": open_pos,
            "pending_approvals": len(pending_props),
            "auto_executed_actions": len(auto_exec),
            "projected_savings_usd": total_savings,
            "master_data_health_score": health_rep.score,
            "safe_for_autonomy": health_rep.safe_for_autonomy,
        },
        "drift_alerts": drift_alerts,
        "bandit_rl": {
            "pulls": (pol.bandit_state or {}).get("pulls", [0, 0, 0, 0]),
            "total_updates": (pol.bandit_state or {}).get("total_updates", 0),
            "recent_mean_reward": (pol.bandit_state or {}).get("recent_mean_reward", 0.0),
        },
        "recent_proposals": [
            {
                "id": p.id,
                "po_number": p.po_number,
                "sku": p.sku,
                "status": p.status,
                "policy_tier": p.policy_tier,
                "expected_savings_usd": p.expected_savings_usd,
            }
            for p in props[:10]
        ],
    }


@app.post("/v1/demo/seed", tags=["Dashboard"])
async def seed_demo_workspace(
    auth: AuthContext = Depends(require_roles("owner", "buyer")),
    db: Session = Depends(get_db),
):
    """Seed realistic multi-warehouse, multi-supplier sample data inside the authenticated workspace."""
    tenant_id = auth.tenant_id
    _get_or_create_policy(db, tenant_id)

    suppliers = [
        dict(
            supplier_code="SUP-SZ",
            name="Shenzhen Electronics Co.",
            country="China",
            contact_email="dispatch@shenzhen-elec.example",
            quoted_lead_time_days=14,
            observed_late_rate=0.45,
            observed_mean_delay=3.2,
        ),
        dict(
            supplier_code="SUP-DE",
            name="Deutsche Precision GmbH",
            country="Germany",
            contact_email="orders@deutsche-prec.example",
            quoted_lead_time_days=8,
            observed_late_rate=0.12,
            observed_mean_delay=0.4,
        ),
        dict(
            supplier_code="SUP-IN",
            name="Pune Components Pvt Ltd",
            country="India",
            contact_email="sales@pune-comp.example",
            quoted_lead_time_days=5,
            observed_late_rate=0.18,
            observed_mean_delay=0.8,
        ),
    ]
    for s in suppliers:
        if not db.query(SupplierRecord).filter_by(tenant_id=tenant_id, supplier_code=s["supplier_code"]).first():
            db.add(SupplierRecord(tenant_id=tenant_id, **s))

    skus = [
        dict(
            sku="DSP-042",
            name='OLED Display Module 6.1"',
            primary_supplier_code="SUP-SZ",
            current_stock=110,
            reorder_point=80,
            unit_cost=28.50,
            stockout_cost_per_unit=68.00,
            daily_demand=9.0,
            warehouse_balances={"WH-A-Chennai": 45, "WH-B-Pune": 65},
            backup_suppliers=[
                {
                    "supplier_id": "SUP-IN",
                    "unit_cost_delta": 3.50,
                    "moq": 50,
                    "max_qty": 300,
                    "lead_time_days": 5,
                }
            ],
        ),
        dict(
            sku="PCB-204",
            name="PCB Main Board v4",
            primary_supplier_code="SUP-DE",
            current_stock=180,
            reorder_point=60,
            unit_cost=45.00,
            stockout_cost_per_unit=110.00,
            daily_demand=6.0,
            warehouse_balances={"WH-A-Chennai": 120, "WH-B-Pune": 60},
            backup_suppliers=[],
        ),
    ]
    for k in skus:
        if not db.query(SKURecord).filter_by(tenant_id=tenant_id, sku=k["sku"]).first():
            db.add(SKURecord(tenant_id=tenant_id, **k))

    if not db.query(PurchaseOrderRecord).filter_by(tenant_id=tenant_id, po_number="PO-2026-0891").first():
        db.add(
            PurchaseOrderRecord(
                tenant_id=tenant_id,
                po_number="PO-2026-0891",
                sku="DSP-042",
                supplier_code="SUP-SZ",
                target_warehouse="WH-A-Chennai",
                quantity=100,
                unit_price=28.50,
                scheduled_days=14,
                eta_days_from_now=5,
                status="in_transit",
            )
        )

    if db.query(ReceiptRecord).filter_by(tenant_id=tenant_id, supplier_code="SUP-SZ").count() == 0:
        for idx, actual in enumerate([14, 15, 14, 16, 17, 19, 20, 21], start=1):
            db.add(
                ReceiptRecord(
                    tenant_id=tenant_id,
                    po_number=f"PO-HIST-{idx:03d}",
                    supplier_code="SUP-SZ",
                    sku="DSP-042",
                    quantity_received=100,
                    promised_lead_days=14.0,
                    actual_lead_days=float(actual),
                )
            )

    db.commit()
    return {"seeded": True, "tenant_id": tenant_id, "sample_po": "PO-2026-0891", "sample_sku": "DSP-042"}


# ── Frontend CRUD: Suppliers, SKUs, Purchase Orders, Signals ─────────────────


@app.get("/v1/suppliers", tags=["Inventory & Orders CRUD"])
async def list_suppliers(
    auth: AuthContext = Depends(require_roles("owner", "buyer", "viewer")),
    db: Session = Depends(get_db),
):
    rows = db.query(SupplierRecord).filter_by(tenant_id=auth.tenant_id).order_by(SupplierRecord.name.asc()).all()
    return {"count": len(rows), "suppliers": [_serialize_supplier(r) for r in rows]}


@app.post("/v1/suppliers", status_code=201, tags=["Inventory & Orders CRUD"])
async def create_supplier(
    req: SupplierUpsertRequest,
    auth: AuthContext = Depends(require_roles("owner", "buyer")),
    db: Session = Depends(get_db),
):
    if db.query(SupplierRecord).filter_by(tenant_id=auth.tenant_id, supplier_code=req.supplier_code).first():
        raise HTTPException(status_code=409, detail="Supplier code already exists in workspace.")
    row = SupplierRecord(tenant_id=auth.tenant_id, **req.model_dump())
    db.add(row)
    db.commit()
    db.refresh(row)
    return _serialize_supplier(row)


@app.put("/v1/suppliers/{supplier_code}", tags=["Inventory & Orders CRUD"])
async def update_supplier(
    supplier_code: str,
    req: SupplierUpsertRequest,
    auth: AuthContext = Depends(require_roles("owner", "buyer")),
    db: Session = Depends(get_db),
):
    row = db.query(SupplierRecord).filter_by(tenant_id=auth.tenant_id, supplier_code=supplier_code).first()
    if not row:
        raise HTTPException(status_code=404, detail="Supplier not found.")
    row.name = req.name
    row.country = req.country
    row.contact_email = req.contact_email
    row.quoted_lead_time_days = req.quoted_lead_time_days
    db.commit()
    return _serialize_supplier(row)


@app.delete("/v1/suppliers/{supplier_code}", tags=["Inventory & Orders CRUD"])
async def delete_supplier(
    supplier_code: str,
    auth: AuthContext = Depends(require_roles("owner")),
    db: Session = Depends(get_db),
):
    row = db.query(SupplierRecord).filter_by(tenant_id=auth.tenant_id, supplier_code=supplier_code).first()
    if not row:
        raise HTTPException(status_code=404, detail="Supplier not found.")
    db.delete(row)
    db.commit()
    return {"deleted": True, "supplier_code": supplier_code}


@app.get("/v1/skus", tags=["Inventory & Orders CRUD"])
async def list_skus(
    low_stock: bool = Query(default=False),
    auth: AuthContext = Depends(require_roles("owner", "buyer", "viewer")),
    db: Session = Depends(get_db),
):
    rows = db.query(SKURecord).filter_by(tenant_id=auth.tenant_id).order_by(SKURecord.sku.asc()).all()
    if low_stock:
        rows = [r for r in rows if r.current_stock <= r.reorder_point]
    return {"count": len(rows), "skus": [_serialize_sku(r) for r in rows]}


@app.post("/v1/skus", status_code=201, tags=["Inventory & Orders CRUD"])
async def create_sku(
    req: SKUUpsertRequest,
    auth: AuthContext = Depends(require_roles("owner", "buyer")),
    db: Session = Depends(get_db),
):
    if db.query(SKURecord).filter_by(tenant_id=auth.tenant_id, sku=req.sku).first():
        raise HTTPException(status_code=409, detail="SKU already exists in workspace.")
    if sum(req.warehouse_balances.values()) > req.current_stock:
        raise HTTPException(status_code=400, detail="Sum of warehouse balances exceeds current_stock.")
    row = SKURecord(tenant_id=auth.tenant_id, **req.model_dump())
    db.add(row)
    db.commit()
    db.refresh(row)
    return _serialize_sku(row)


@app.put("/v1/skus/{sku_code}", tags=["Inventory & Orders CRUD"])
async def update_sku(
    sku_code: str,
    req: SKUUpsertRequest,
    auth: AuthContext = Depends(require_roles("owner", "buyer")),
    db: Session = Depends(get_db),
):
    row = db.query(SKURecord).filter_by(tenant_id=auth.tenant_id, sku=sku_code).first()
    if not row:
        raise HTTPException(status_code=404, detail="SKU not found.")
    if sum(req.warehouse_balances.values()) > req.current_stock:
        raise HTTPException(status_code=400, detail="Sum of warehouse balances exceeds current_stock.")
    for k, v in req.model_dump(exclude={"sku"}).items():
        setattr(row, k, v)
    db.commit()
    return _serialize_sku(row)


@app.delete("/v1/skus/{sku_code}", tags=["Inventory & Orders CRUD"])
async def delete_sku(
    sku_code: str,
    auth: AuthContext = Depends(require_roles("owner")),
    db: Session = Depends(get_db),
):
    row = db.query(SKURecord).filter_by(tenant_id=auth.tenant_id, sku=sku_code).first()
    if not row:
        raise HTTPException(status_code=404, detail="SKU not found.")
    db.delete(row)
    db.commit()
    return {"deleted": True, "sku": sku_code}


@app.get("/v1/orders", tags=["Inventory & Orders CRUD"])
async def list_orders(
    status_filter: Optional[str] = Query(default=None, alias="status"),
    auth: AuthContext = Depends(require_roles("owner", "buyer", "viewer")),
    db: Session = Depends(get_db),
):
    q = db.query(PurchaseOrderRecord).filter_by(tenant_id=auth.tenant_id)
    if status_filter:
        q = q.filter_by(status=status_filter)
    rows = q.order_by(PurchaseOrderRecord.id.desc()).all()
    return {"count": len(rows), "orders": [_serialize_order(r) for r in rows]}


@app.post("/v1/orders", status_code=201, tags=["Inventory & Orders CRUD"])
async def create_order(
    req: OrderUpsertRequest,
    auth: AuthContext = Depends(require_roles("owner", "buyer")),
    db: Session = Depends(get_db),
):
    if db.query(PurchaseOrderRecord).filter_by(tenant_id=auth.tenant_id, po_number=req.po_number).first():
        raise HTTPException(status_code=409, detail="PO number already exists in workspace.")
    row = PurchaseOrderRecord(tenant_id=auth.tenant_id, **req.model_dump())
    db.add(row)
    db.commit()
    db.refresh(row)
    return _serialize_order(row)


@app.put("/v1/orders/{po_number}", tags=["Inventory & Orders CRUD"])
async def update_order(
    po_number: str,
    req: OrderUpsertRequest,
    auth: AuthContext = Depends(require_roles("owner", "buyer")),
    db: Session = Depends(get_db),
):
    row = db.query(PurchaseOrderRecord).filter_by(tenant_id=auth.tenant_id, po_number=po_number).first()
    if not row:
        raise HTTPException(status_code=404, detail="PO not found.")
    for k, v in req.model_dump(exclude={"po_number"}).items():
        setattr(row, k, v)
    db.commit()
    return _serialize_order(row)


@app.get("/v1/signals", tags=["Signals & Decisions"])
async def list_signals(
    auth: AuthContext = Depends(require_roles("owner", "buyer", "viewer")),
    db: Session = Depends(get_db),
):
    rows = (
        db.query(InboundSignalRecord)
        .filter_by(tenant_id=auth.tenant_id)
        .order_by(InboundSignalRecord.id.desc())
        .limit(50)
        .all()
    )
    return {
        "count": len(rows),
        "signals": [
            {
                "id": r.id,
                "sender_email": r.sender_email,
                "po_number": r.po_number,
                "extraction_confidence": r.extraction_confidence,
                "parser_backend": r.parser_backend,
                "parsed": r.parsed_json,
                "created_at": r.created_at.isoformat(),
            }
            for r in rows
        ],
    }


# ── Connectors ───────────────────────────────────────────────────────────────


@app.post("/v1/connectors/sync/csv", tags=["ERP Connectors"])
async def sync_inventory_csv(
    req: CSVSyncRequest,
    auth: AuthContext = Depends(require_roles("owner", "buyer")),
    db: Session = Depends(get_db),
):
    try:
        rows = StandaloneCSVConnector.parse_inventory_csv(req.csv_text)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    existing_map = {
        k.sku: k
        for k in db.query(SKURecord).filter_by(tenant_id=auth.tenant_id).all()
    }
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


@app.post("/v1/connectors/sync/zoho", tags=["ERP Connectors"])
async def sync_from_zoho_sandbox(
    auth: AuthContext = Depends(require_roles("owner", "buyer")),
):
    """Pull open POs & multi-warehouse balances from Zoho Inventory REST API v1."""
    zoho = ZohoInventoryConnector(transport=_ZOHO_SANDBOX)
    pos = await zoho.fetch_open_pos()
    items = await zoho.fetch_warehouse_balances()
    return {
        "connector": zoho.name,
        "tenant_id": auth.tenant_id,
        "pulled_open_pos": len(pos),
        "pulled_items": len(items),
        "sample_po": pos[0] if pos else None,
        "sample_item": items[0] if items else None,
    }


# ── Core Neuro-Symbolic Signal -> MILP -> Critic -> Policy Gate Pipeline ────


@app.post("/v1/signals/email", tags=["Signals & Decisions"])
async def ingest_supplier_email(
    req: EmailIngestRequest,
    auth: AuthContext = Depends(require_roles("owner", "buyer")),
    db: Session = Depends(get_db),
):
    """Full Neuro-Symbolic Pipeline: Parse -> Conformal ML -> MILP -> Rust Critic -> Policy Gate."""
    tenant_id = auth.tenant_id
    idem_key = req.idempotency_key or str(uuid.uuid4())
    existing_sig = db.query(InboundSignalRecord).filter_by(
        tenant_id=tenant_id, idempotency_key=idem_key
    ).first()
    if existing_sig:
        return {"idempotent_replay": True, "signal_id": existing_sig.id, "parsed": existing_sig.parsed_json}

    open_pos = db.query(PurchaseOrderRecord).filter_by(tenant_id=tenant_id).all()
    known_po_map = {
        po.po_number: {
            "unit_price": po.unit_price,
            "quantity": po.quantity,
            "sku": po.sku,
            "expected_delivery": (date.today() + timedelta(days=po.eta_days_from_now)).isoformat(),
        }
        for po in open_pos
    }

    parsed = parse_supplier_email(req.raw_text, known_open_pos=known_po_map, prefer_llm=req.prefer_llm)

    sig_row = InboundSignalRecord(
        tenant_id=tenant_id,
        idempotency_key=idem_key,
        sender_email=req.sender_email,
        raw_text=req.raw_text,
        parsed_json=parsed.model_dump(),
        po_number=parsed.po_number,
        extraction_confidence=parsed.extraction_confidence,
        parser_backend=parsed.parser_backend,
    )
    db.add(sig_row)
    db.commit()
    db.refresh(sig_row)

    po = (
        db.query(PurchaseOrderRecord)
        .filter_by(tenant_id=tenant_id, po_number=parsed.po_number)
        .first()
        if parsed.po_number
        else None
    )
    if po is None:
        return {
            "signal_id": sig_row.id,
            "parsed": parsed.model_dump(),
            "proposal": None,
            "status": "needs_po_matching",
        }

    sku = db.query(SKURecord).filter_by(tenant_id=tenant_id, sku=po.sku).first()
    sup = db.query(SupplierRecord).filter_by(tenant_id=tenant_id, supplier_code=po.supplier_code).first()
    pol_row = _get_or_create_policy(db, tenant_id)
    bandit = _load_bandit(pol_row)
    forecaster = get_forecaster()

    aci_state = OnlineACIState(alpha_t=sup.aci_alpha_t if sup else 0.10)
    if sup and sup.aci_residuals:
        aci_state.residuals.extend(sup.aci_residuals[-80:])
    else:
        aci_state.seed_residuals(forecaster.cal_residuals_sample)

    delay_pred = await asyncio.to_thread(
        forecaster.predict_order,
        scheduled_days=po.scheduled_days,
        quantity=po.quantity,
        unit_price=po.unit_price,
        supplier_late_rate=sup.observed_late_rate if sup else 0.25,
        supplier_mean_delay=sup.observed_mean_delay if sup else 1.5,
        aci_state=aci_state,
    )
    po.conformal_p90_delay = delay_pred.p90_upper_conformal_days
    po.late_probability = delay_pred.late_probability

    target_wh = po.target_warehouse
    balances = dict((sku.warehouse_balances or {}) if sku else {})
    target_stock = float(balances.get(target_wh, sku.current_stock if sku else 0))
    donor_wh = None
    donor_stock = 0.0
    for wh_name, wh_qty in balances.items():
        if wh_name != target_wh and float(wh_qty) > donor_stock:
            donor_wh = wh_name
            donor_stock = float(wh_qty)

    daily_dem = float(sku.daily_demand if sku else 8.0)
    unit_cost = float(sku.unit_cost if sku else po.unit_price)
    stockout_cost = float(sku.stockout_cost_per_unit if sku else unit_cost * 2.2)
    days_of_stock = target_stock / max(daily_dem, 0.1)
    effective_eta = max(1.0, float(po.eta_days_from_now + parsed.eta_slip_days))

    context = bandit.build_context(
        unit_cost=unit_cost,
        stockout_cost_per_unit=stockout_cost,
        supplier_cusum=float(sup.cusum_stat if sup else 0.0),
        days_of_stock=days_of_stock,
        conformal_delay_upper=max(delay_pred.p90_upper_conformal_days, float(parsed.eta_slip_days) * 0.4),
    )
    arm = bandit.select_arm(context, explore=True)

    backups = (sku.backup_suppliers or []) if sku else []
    backup = backups[0] if backups else {}
    orig_rem = float(
        parsed.delayed_remaining_qty
        if parsed.delayed_remaining_qty is not None
        else max(0, po.quantity - po.received_quantity - (parsed.partial_shipped_qty or 0))
    )

    m_req = MitigationRequest(
        sku=po.sku,
        order_number=po.po_number,
        target_warehouse=target_wh,
        donor_warehouse=donor_wh,
        target_stock=target_stock,
        donor_stock=donor_stock,
        donor_min_reserve=max(10.0, daily_dem * 1.5),
        orig_remaining_qty=orig_rem,
        orig_eta_days=effective_eta,
        conformal_delay_upper=max(delay_pred.p90_upper_conformal_days, 2.0),
        target_daily_demand=daily_dem,
        donor_daily_demand=daily_dem * 0.45 if donor_wh else 0.0,
        unit_cost=unit_cost,
        stockout_cost_per_unit=stockout_cost,
        backup_supplier_id=backup.get("supplier_id"),
        backup_unit_cost_delta=float(backup.get("unit_cost_delta", 3.5)),
        backup_moq=int(backup.get("moq", 50)),
        backup_max_qty=int(backup.get("max_qty", 300)),
        backup_lead_days=float(backup.get("lead_time_days", 6.0)),
        budget_cap_usd=float(pol_row.budget_cap_usd),
        risk_aversion_multiplier=arm.risk_multiplier,
    )
    plan = await asyncio.to_thread(optimize_with_self_healing_critic, m_req, n_rollouts=3000)

    health_report = _compute_tenant_health(db, tenant_id)
    pol_cfg = AutonomyPolicyConfig(
        auto_execute_enabled=pol_row.auto_execute_enabled,
        max_auto_transfer_cost_usd=pol_row.max_auto_transfer_cost_usd,
        max_auto_transfer_units=pol_row.max_auto_transfer_units,
        min_signal_confidence=pol_row.min_signal_confidence,
        min_data_health_score=pol_row.min_data_health_score,
    )
    verdict = evaluate_policy_gate(
        plan=plan,
        policy=pol_cfg,
        signal_confidence=parsed.extraction_confidence,
        price_delta_usd=parsed.unit_price_delta,
        data_health_score=health_report.score,
        supplier_forced_review=(sup.rejections_count >= 2) if sup else False,
    )

    writebacks: List[Dict[str, Any]] = []
    status_val = "pending_approval" if verdict.requires_human_approval else "auto_executed"

    if verdict.auto_execute_transfer and plan.transfer_qty > 0 and donor_wh:
        connector = _connector_for(req.connector)
        wb = await connector.create_warehouse_transfer(
            sku=po.sku,
            source_warehouse=donor_wh,
            dest_warehouse=target_wh,
            quantity=plan.transfer_qty,
            idempotency_key=f"tr-{idem_key}",
        )
        writebacks.append(asdict(wb))
        if wb.ok and sku:
            updated_bal = dict(sku.warehouse_balances or {})
            updated_bal[donor_wh] = max(0, int(updated_bal.get(donor_wh, 0)) - plan.transfer_qty)
            updated_bal[target_wh] = int(updated_bal.get(target_wh, 0)) + plan.transfer_qty
            sku.warehouse_balances = updated_bal

    plan_dict = asdict(plan)
    plan_dict["target_warehouse"] = target_wh
    plan_dict["donor_warehouse"] = donor_wh

    proposal = DecisionProposalRecord(
        tenant_id=tenant_id,
        signal_id=sig_row.id,
        po_number=po.po_number,
        sku=po.sku,
        supplier_code=po.supplier_code,
        bandit_arm_index=arm.index,
        bandit_arm_name=arm.name,
        bandit_context=context.tolist(),
        plan_json=plan_dict,
        critic_trace=plan.critic_trace,
        policy_tier=verdict.tier,
        policy_reasons=verdict.reasons,
        approval_signature=verdict.approval_signature,
        status=status_val,
        erp_writeback_log=writebacks,
        expected_savings_usd=plan.expected_savings_usd,
    )
    db.add(proposal)
    db.commit()
    db.refresh(proposal)

    return {
        "signal_id": sig_row.id,
        "proposal_id": proposal.id,
        "parsed": parsed.model_dump(),
        "conformal_forecast": asdict(delay_pred),
        "bandit_arm": {"index": arm.index, "name": arm.name, "risk_multiplier": arm.risk_multiplier},
        "mitigation_plan": plan_dict,
        "policy_verdict": asdict(verdict),
        "erp_writebacks": writebacks,
        "master_data_health_score": health_report.score,
    }


@app.get("/v1/proposals", tags=["Signals & Decisions"])
def list_proposals(
    auth: AuthContext = Depends(require_roles("owner", "buyer", "viewer")),
    db: Session = Depends(get_db),
):
    rows = (
        db.query(DecisionProposalRecord)
        .filter_by(tenant_id=auth.tenant_id)
        .order_by(DecisionProposalRecord.id.desc())
        .limit(50)
        .all()
    )
    return {
        "count": len(rows),
        "proposals": [
            {
                "id": r.id,
                "po_number": r.po_number,
                "sku": r.sku,
                "status": r.status,
                "policy_tier": r.policy_tier,
                "policy_reasons": r.policy_reasons,
                "bandit_arm": r.bandit_arm_name,
                "expected_savings_usd": r.expected_savings_usd,
                "plan": r.plan_json,
                "critic_trace": r.critic_trace,
                "erp_writebacks": r.erp_writeback_log,
            }
            for r in rows
        ],
    }


@app.post("/v1/proposals/{proposal_id}/decide", tags=["Signals & Decisions"])
async def decide_proposal(
    proposal_id: int,
    req: ProposalDecisionRequest,
    auth: AuthContext = Depends(require_roles("owner", "buyer")),
    db: Session = Depends(get_db),
):
    """1-click Approve / Edit / Reject with atomic CAS race-guard, ERP write-back & RL update."""
    # Atomic Compare-And-Swap claim: only ONE concurrent caller can transition from pending_approval/auto_executed -> processing
    claimed = (
        db.query(DecisionProposalRecord)
        .filter(
            DecisionProposalRecord.id == proposal_id,
            DecisionProposalRecord.tenant_id == auth.tenant_id,
            DecisionProposalRecord.status.in_(["pending_approval", "auto_executed"]),
        )
        .update({"status": "processing"}, synchronize_session=False)
    )
    db.commit()

    prop = db.query(DecisionProposalRecord).filter_by(id=proposal_id, tenant_id=auth.tenant_id).first()
    if not prop:
        raise HTTPException(status_code=404, detail="Proposal not found")
    if claimed == 0:
        return {"idempotent_replay": True, "proposal_id": prop.id, "status": prop.status}

    plan = dict(prop.plan_json or {})
    edited = any(
        v is not None for v in (req.edited_transfer_qty, req.edited_split_qty, req.edited_expedite)
    )
    if req.edited_transfer_qty is not None:
        plan["transfer_qty"] = req.edited_transfer_qty
    if req.edited_split_qty is not None:
        plan["split_qty"] = req.edited_split_qty
    if req.edited_expedite is not None:
        plan["expedite"] = req.edited_expedite

    writebacks = list(prop.erp_writeback_log or [])
    sup = db.query(SupplierRecord).filter_by(tenant_id=prop.tenant_id, supplier_code=prop.supplier_code).first()
    sku = db.query(SKURecord).filter_by(tenant_id=prop.tenant_id, sku=prop.sku).first()

    if req.decision == "approved":
        connector = _connector_for(req.connector)
        if plan.get("split_qty", 0) > 0 and sku and sku.backup_suppliers:
            b = sku.backup_suppliers[0]
            eta_iso = (date.today() + timedelta(days=int(b.get("lead_time_days", 6)))).isoformat()
            wb = await connector.create_split_purchase_order(
                sku=prop.sku,
                backup_supplier_id=b["supplier_id"],
                quantity=int(plan["split_qty"]),
                unit_price=round(float(sku.unit_cost) + float(b.get("unit_cost_delta", 3.0)), 2),
                expected_delivery_iso=eta_iso,
                idempotency_key=f"split-{prop.id}",
            )
            writebacks.append(asdict(wb))
        prop.status = "approved"
    else:
        prop.status = "rejected"
        if sup:
            sup.rejections_count += 1
        pol_row = _get_or_create_policy(db, prop.tenant_id)
        bandit = _load_bandit(pol_row)
        if prop.bandit_context:
            bandit.update(prop.bandit_arm_index, prop.bandit_context, reward=-0.5)
            pol_row.bandit_state = bandit.to_state_dict()

    prop.edited_by_human = edited
    prop.plan_json = plan
    prop.erp_writeback_log = writebacks
    db.commit()
    return {"proposal_id": prop.id, "status": prop.status, "edited": edited, "erp_writebacks": writebacks}


@app.post("/v1/proposals/{proposal_id}/rollback", tags=["Signals & Decisions"])
async def rollback_proposal(
    proposal_id: int,
    connector_mode: Literal["standalone_csv", "zoho_sandbox"] = Query(default="standalone_csv"),
    auth: AuthContext = Depends(require_roles("owner", "buyer")),
    db: Session = Depends(get_db),
):
    """Reverse an auto-executed Tier-0 warehouse transfer atomically (CAS-guarded) and update RL feedback."""
    prop = db.query(DecisionProposalRecord).filter_by(id=proposal_id, tenant_id=auth.tenant_id).first()
    if not prop:
        raise HTTPException(status_code=404, detail="Proposal not found.")
    if prop.status in ("rolled_back", "rolling_back"):
        return {"idempotent_replay": True, "proposal_id": prop.id, "status": prop.status}

    writebacks = list(prop.erp_writeback_log or [])
    transfer_wb = next((w for w in writebacks if w.get("operation") == "create_warehouse_transfer" and w.get("ok")), None)
    if not transfer_wb:
        raise HTTPException(status_code=400, detail="No executed warehouse transfer found on this proposal to roll back.")

    claimed = (
        db.query(DecisionProposalRecord)
        .filter(
            DecisionProposalRecord.id == proposal_id,
            DecisionProposalRecord.tenant_id == auth.tenant_id,
            DecisionProposalRecord.status.notin_(["rolled_back", "rolling_back"]),
        )
        .update({"status": "rolling_back"}, synchronize_session=False)
    )
    db.commit()
    if claimed == 0:
        return {"idempotent_replay": True, "proposal_id": proposal_id, "status": "rolled_back"}

    prop = db.query(DecisionProposalRecord).filter_by(id=proposal_id, tenant_id=auth.tenant_id).first()
    plan = dict(prop.plan_json or {})
    qty = int(plan.get("transfer_qty", 0))
    donor_wh = plan.get("donor_warehouse")
    target_wh = plan.get("target_warehouse")

    connector = _connector_for(connector_mode)
    rev = await connector.create_warehouse_transfer(
        sku=prop.sku,
        source_warehouse=target_wh or "WH-A",
        dest_warehouse=donor_wh or "WH-B",
        quantity=qty,
        idempotency_key=f"rollback-{prop.id}",
    )
    writebacks.append({**asdict(rev), "is_rollback": True})

    sku = db.query(SKURecord).filter_by(tenant_id=auth.tenant_id, sku=prop.sku).first()
    if rev.ok and sku and donor_wh and target_wh:
        bal = dict(sku.warehouse_balances or {})
        bal[target_wh] = max(0, int(bal.get(target_wh, 0)) - qty)
        bal[donor_wh] = int(bal.get(donor_wh, 0)) + qty
        sku.warehouse_balances = bal

    prop.status = "rolled_back"
    prop.erp_writeback_log = writebacks

    pol_row = _get_or_create_policy(db, auth.tenant_id)
    bandit = _load_bandit(pol_row)
    if prop.bandit_context:
        bandit.update(prop.bandit_arm_index, prop.bandit_context, reward=-0.6)
        pol_row.bandit_state = bandit.to_state_dict()

    db.commit()
    return {"proposal_id": prop.id, "status": "rolled_back", "reversal_writeback": asdict(rev)}


@app.post("/v1/receipts/record", tags=["Closed-Loop Feedback"])
async def record_receipt(
    req: ReceiptRecordRequest,
    auth: AuthContext = Depends(require_roles("owner", "buyer")),
    db: Session = Depends(get_db),
):
    """Record actual delivery -> closes Online ACI, Page's CUSUM drift, and LinUCB Bandit reward."""
    tenant_id = auth.tenant_id
    po = db.query(PurchaseOrderRecord).filter_by(tenant_id=tenant_id, po_number=req.po_number).first()
    if not po:
        raise HTTPException(status_code=404, detail=f"PO {req.po_number} not found")

    sup = db.query(SupplierRecord).filter_by(tenant_id=tenant_id, supplier_code=po.supplier_code).first()
    rec = ReceiptRecord(
        tenant_id=tenant_id,
        po_number=po.po_number,
        supplier_code=po.supplier_code,
        sku=po.sku,
        quantity_received=req.quantity_received,
        promised_lead_days=float(po.scheduled_days),
        actual_lead_days=float(req.actual_lead_days),
        realized_stockout_cost_usd=float(req.realized_stockout_cost_usd),
    )
    db.add(rec)
    po.received_quantity += req.quantity_received
    if po.received_quantity >= po.quantity:
        po.status = "delivered"

    aci_update = {}
    cusum_res = None
    if sup:
        actual_delay = float(req.actual_lead_days) - float(po.scheduled_days)
        aci = OnlineACIState(alpha_t=sup.aci_alpha_t)
        if sup.aci_residuals:
            aci.residuals.extend(sup.aci_residuals[-80:])
        aci_update = aci.update(actual_delay=actual_delay, base_upper_pred=max(0.0, po.conformal_p90_delay - 1.0))
        sup.aci_alpha_t = aci.alpha_t
        sup.aci_residuals = list(aci.residuals)

        all_recs = db.query(ReceiptRecord).filter_by(tenant_id=tenant_id, supplier_code=sup.supplier_code).all()
        residuals = [float(r.actual_lead_days - r.promised_lead_days) for r in all_recs] + [actual_delay]
        cusum_res = detect_supplier_cusum_drift(sup.supplier_code, residuals)
        sup.cusum_stat = cusum_res.cusum_stat
        sup.observed_mean_delay = cusum_res.observed_mean_delay

    prop = (
        db.query(DecisionProposalRecord)
        .filter_by(tenant_id=tenant_id, po_number=po.po_number)
        .order_by(DecisionProposalRecord.id.desc())
        .first()
    )
    bandit_updated = False
    if prop and prop.realized_reward is None and prop.bandit_context:
        pol_row = _get_or_create_policy(db, tenant_id)
        bandit = _load_bandit(pol_row)
        do_nothing = max(float(prop.plan_json.get("do_nothing_cost_usd", 1000.0)), 100.0)
        direct_cost = float(prop.plan_json.get("direct_action_cost_usd", 0.0))
        realized_total = direct_cost + req.realized_stockout_cost_usd
        reward = max(-1.0, min(1.0, (do_nothing - realized_total) / do_nothing))
        bandit.update(prop.bandit_arm_index, prop.bandit_context, reward=reward)
        pol_row.bandit_state = bandit.to_state_dict()
        prop.realized_reward = round(reward, 4)
        bandit_updated = True

    db.commit()
    return {
        "po_number": po.po_number,
        "po_status": po.status,
        "aci_update": aci_update,
        "cusum_drift": asdict(cusum_res) if cusum_res else None,
        "bandit_reward_closed": bandit_updated,
    }


@app.get("/v1/audit/master-data", tags=["Risk & Graph"])
def get_master_data_health(
    auth: AuthContext = Depends(require_roles("owner", "buyer", "viewer")),
    db: Session = Depends(get_db),
):
    report = _compute_tenant_health(db, auth.tenant_id)
    return {
        "score": report.score,
        "safe_for_autonomy": report.safe_for_autonomy,
        "issue_count": len(report.issues),
        "issues": [asdict(i) for i in report.issues],
    }


@app.get("/v1/graph/blast-radius", tags=["Risk & Graph"])
def get_blast_radius(
    supplier_code: Optional[str] = Query(default=None),
    country: Optional[str] = Query(default=None),
    auth: AuthContext = Depends(require_roles("owner", "buyer", "viewer")),
    db: Session = Depends(get_db),
):
    sups = db.query(SupplierRecord).filter_by(tenant_id=auth.tenant_id).all()
    skus = db.query(SKURecord).filter_by(tenant_id=auth.tenant_id).all()
    graph = SupplyChainGraph.from_snapshot(
        [{"id": s.supplier_code, "name": s.name, "country": s.country} for s in sups],
        [
            {
                "sku": k.sku,
                "primary_supplier_id": k.primary_supplier_code,
                "unit_cost": k.unit_cost,
                "stockout_cost_per_unit": k.stockout_cost_per_unit,
                "daily_demand": k.daily_demand,
                "warehouse_balances": k.warehouse_balances or {},
                "backup_suppliers": k.backup_suppliers or [],
            }
            for k in skus
        ],
    )
    if supplier_code:
        return asdict(graph.supplier_blast_radius(supplier_code))
    if country:
        return asdict(graph.country_blast_radius(country))
    raise HTTPException(status_code=400, detail="Provide either supplier_code or country.")


@app.get("/v1/policy", tags=["Policy & RL"])
async def read_policy(
    auth: AuthContext = Depends(require_roles("owner", "buyer", "viewer")),
    db: Session = Depends(get_db),
):
    pol = _get_or_create_policy(db, auth.tenant_id)
    return {
        "tenant_id": pol.tenant_id,
        "auto_execute_enabled": pol.auto_execute_enabled,
        "max_auto_transfer_cost_usd": pol.max_auto_transfer_cost_usd,
        "max_auto_transfer_units": pol.max_auto_transfer_units,
        "min_signal_confidence": pol.min_signal_confidence,
        "min_data_health_score": pol.min_data_health_score,
        "budget_cap_usd": pol.budget_cap_usd,
        "bandit_summary": {
            "pulls": (pol.bandit_state or {}).get("pulls", [0, 0, 0, 0]),
            "total_updates": (pol.bandit_state or {}).get("total_updates", 0),
            "recent_mean_reward": (pol.bandit_state or {}).get("recent_mean_reward", 0.0),
        },
    }


@app.put("/v1/policy", tags=["Policy & RL"])
async def update_policy(
    req: PolicyUpdateRequest,
    auth: AuthContext = Depends(require_roles("owner")),
    db: Session = Depends(get_db),
):
    """Owner-only: update workspace autonomy guardrails."""
    pol = _get_or_create_policy(db, auth.tenant_id)
    for field in (
        "auto_execute_enabled",
        "max_auto_transfer_cost_usd",
        "max_auto_transfer_units",
        "min_signal_confidence",
        "min_data_health_score",
        "budget_cap_usd",
    ):
        val = getattr(req, field)
        if val is not None:
            setattr(pol, field, val)
    db.commit()
    return await read_policy(auth, db)
