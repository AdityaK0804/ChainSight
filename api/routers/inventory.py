"""Dashboard KPIs, demo seeder, inventory/order CRUD, risk audit, blast-radius graph, and policy router."""

from __future__ import annotations

import math
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from leadlock.graph import SupplyChainGraph

from ..auth import AuthContext, require_roles
from ..database import get_db
from ..models import (
    DecisionProposalRecord,
    PurchaseOrderRecord,
    ReceiptRecord,
    SKURecord,
    SupplierRecord,
)
from ..schemas import OrderUpsertRequest, PolicyUpdateRequest, SKUUpsertRequest, SupplierUpsertRequest
from ..services.health import compute_tenant_health, get_or_create_policy

router = APIRouter()


def _norm_utc(ts: Optional[datetime]) -> Optional[datetime]:
    if ts is None:
        return None
    return ts if ts.tzinfo is not None else ts.replace(tzinfo=timezone.utc)


def compute_order_arrival_at(o: PurchaseOrderRecord, now: Optional[datetime] = None) -> datetime:
    """Return canonical expected arrival timestamp for a PO (backfilling legacy rows from placed_at + eta)."""
    if o.expected_arrival_at is not None:
        return _norm_utc(o.expected_arrival_at)  # type: ignore[return-value]
    base = _norm_utc(o.order_placed_at) or _norm_utc(o.created_at) or (now or datetime.now(timezone.utc))
    return base + timedelta(days=int(o.eta_days_from_now or 0))


def compute_remaining_eta_days(o: PurchaseOrderRecord, now: Optional[datetime] = None) -> int:
    """Dynamically compute remaining days until expected arrival so ETAs count down over time."""
    if o.status in ("delivered", "cancelled"):
        return 0
    ref_now = _norm_utc(now) or datetime.now(timezone.utc)
    arrival_at = compute_order_arrival_at(o, ref_now)
    delta_days = (arrival_at - ref_now).total_seconds() / 86400.0
    if delta_days >= 0:
        return int(math.ceil(delta_days - 1e-6))
    return int(math.floor(delta_days + 1e-6))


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
        "category": k.category,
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
    now_utc = datetime.now(timezone.utc)
    arrival_at = compute_order_arrival_at(o, now_utc)
    rem_eta = compute_remaining_eta_days(o, now_utc)
    return {
        "id": o.id,
        "po_number": o.po_number,
        "sku": o.sku,
        "supplier_code": o.supplier_code,
        "target_warehouse": o.target_warehouse,
        "shipping_mode": o.shipping_mode,
        "quantity": o.quantity,
        "received_quantity": o.received_quantity,
        "remaining_quantity": max(0, o.quantity - o.received_quantity),
        "unit_price": o.unit_price,
        "scheduled_days": o.scheduled_days,
        "eta_days_from_now": rem_eta,
        "expected_arrival_at": arrival_at.isoformat(),
        "parent_po_number": o.parent_po_number,
        "source_proposal_id": o.source_proposal_id,
        "status": o.status,
        "conformal_p90_delay": o.conformal_p90_delay,
        "predicted_raw_q90_delay": o.predicted_raw_q90_delay,
        "predicted_conformal_margin": o.predicted_conformal_margin,
        "predicted_p90_bound": o.predicted_p90_bound,
        "forecast_model_version": o.forecast_model_version,
        "forecast_schema_version": o.forecast_schema_version,
        "forecast_predicted_at": o.forecast_predicted_at.isoformat() if o.forecast_predicted_at else None,
        "late_probability": o.late_probability,
    }


@router.get("/v1/dashboard/summary", tags=["Dashboard"])
def dashboard_summary(
    auth: AuthContext = Depends(require_roles("owner", "buyer", "viewer")),
    db: Session = Depends(get_db),
):
    tid = auth.tenant_id
    skus = db.query(SKURecord).filter_by(tenant_id=tid).all()
    orders = db.query(PurchaseOrderRecord).filter_by(tenant_id=tid).all()
    props = db.query(DecisionProposalRecord).filter_by(tenant_id=tid).order_by(DecisionProposalRecord.id.desc()).all()
    pol = get_or_create_policy(db, tid)
    health_rep = compute_tenant_health(db, tid)

    low_stock = sum(1 for k in skus if k.current_stock <= k.reorder_point)
    open_pos = sum(1 for o in orders if o.status not in ("delivered", "cancelled"))
    pending_props = [p for p in props if p.status == "pending_approval"]
    auto_exec = [p for p in props if p.status == "auto_executed"]
    approved_props = [p for p in props if p.status in ("approved", "auto_executed")]
    blocked_props = [p for p in props if p.status == "blocked"]
    total_savings = round(sum(float(p.expected_savings_usd or 0.0) for p in approved_props), 2)
    drift_alerts = [asdict(i) for i in health_rep.issues if i.code in ("SUPPLIER_DRIFT", "STALE_LEAD_TIME")]

    return {
        "tenant_id": tid,
        "kpis": {
            "total_skus": len(skus),
            "low_stock_skus": low_stock,
            "open_pos": open_pos,
            "pending_approvals": len(pending_props),
            "blocked_proposals": len(blocked_props),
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
                "critic_verdict": p.critic_verdict,
                "expected_savings_usd": p.expected_savings_usd,
            }
            for p in props[:10]
        ],
    }


@router.post("/v1/demo/seed", tags=["Dashboard"])
def seed_demo_workspace(
    auth: AuthContext = Depends(require_roles("owner", "buyer")),
    db: Session = Depends(get_db),
):
    tenant_id = auth.tenant_id
    get_or_create_policy(db, tenant_id)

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
            category="Electronics",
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
            category="Electronics",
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
        now_utc = datetime.now(timezone.utc)
        db.add(
            PurchaseOrderRecord(
                tenant_id=tenant_id,
                po_number="PO-2026-0891",
                sku="DSP-042",
                supplier_code="SUP-SZ",
                target_warehouse="WH-A-Chennai",
                shipping_mode="Standard Class",
                quantity=100,
                unit_price=28.50,
                scheduled_days=14,
                eta_days_from_now=5,
                expected_arrival_at=now_utc + timedelta(days=5),
                status="in_transit",
            )
        )

    if db.query(ReceiptRecord).filter_by(tenant_id=tenant_id, supplier_code="SUP-SZ").count() == 0:
        base_ts = datetime.now(timezone.utc) - timedelta(days=90)
        for idx, actual in enumerate([14, 15, 14, 16, 17, 19, 20, 21], start=1):
            db.add(
                ReceiptRecord(
                    tenant_id=tenant_id,
                    receipt_idempotency_key=f"seed-hist-{idx:03d}",
                    po_number=f"PO-HIST-{idx:03d}",
                    supplier_code="SUP-SZ",
                    sku="DSP-042",
                    quantity_received=100,
                    promised_lead_days=14.0,
                    actual_lead_days=float(actual),
                    received_at=base_ts + timedelta(days=idx * 8),
                )
            )

    db.commit()
    return {"seeded": True, "tenant_id": tenant_id, "sample_po": "PO-2026-0891", "sample_sku": "DSP-042"}


@router.get("/v1/suppliers", tags=["Inventory & Orders CRUD"])
def list_suppliers(
    auth: AuthContext = Depends(require_roles("owner", "buyer", "viewer")),
    db: Session = Depends(get_db),
):
    rows = db.query(SupplierRecord).filter_by(tenant_id=auth.tenant_id).order_by(SupplierRecord.name.asc()).all()
    return {"count": len(rows), "suppliers": [_serialize_supplier(r) for r in rows]}


@router.post("/v1/suppliers", status_code=201, tags=["Inventory & Orders CRUD"])
def create_supplier(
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


@router.put("/v1/suppliers/{supplier_code}", tags=["Inventory & Orders CRUD"])
def update_supplier(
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


@router.delete("/v1/suppliers/{supplier_code}", tags=["Inventory & Orders CRUD"])
def delete_supplier(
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


@router.get("/v1/skus", tags=["Inventory & Orders CRUD"])
def list_skus(
    low_stock: bool = Query(default=False),
    auth: AuthContext = Depends(require_roles("owner", "buyer", "viewer")),
    db: Session = Depends(get_db),
):
    rows = db.query(SKURecord).filter_by(tenant_id=auth.tenant_id).order_by(SKURecord.sku.asc()).all()
    if low_stock:
        rows = [r for r in rows if r.current_stock <= r.reorder_point]
    return {"count": len(rows), "skus": [_serialize_sku(r) for r in rows]}


@router.post("/v1/skus", status_code=201, tags=["Inventory & Orders CRUD"])
def create_sku(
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


@router.put("/v1/skus/{sku_code}", tags=["Inventory & Orders CRUD"])
def update_sku(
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


@router.delete("/v1/skus/{sku_code}", tags=["Inventory & Orders CRUD"])
def delete_sku(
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


@router.get("/v1/orders", tags=["Inventory & Orders CRUD"])
def list_orders(
    status_filter: Optional[str] = Query(default=None, alias="status"),
    auth: AuthContext = Depends(require_roles("owner", "buyer", "viewer")),
    db: Session = Depends(get_db),
):
    q = db.query(PurchaseOrderRecord).filter_by(tenant_id=auth.tenant_id)
    if status_filter:
        q = q.filter_by(status=status_filter)
    rows = q.order_by(PurchaseOrderRecord.id.desc()).all()
    return {"count": len(rows), "orders": [_serialize_order(r) for r in rows]}


@router.post("/v1/orders", status_code=201, tags=["Inventory & Orders CRUD"])
def create_order(
    req: OrderUpsertRequest,
    auth: AuthContext = Depends(require_roles("owner", "buyer")),
    db: Session = Depends(get_db),
):
    from ..services.forecasting import score_and_persist_po_forecast

    if db.query(PurchaseOrderRecord).filter_by(tenant_id=auth.tenant_id, po_number=req.po_number).first():
        raise HTTPException(status_code=409, detail="PO number already exists in workspace.")
    payload = req.model_dump(exclude_none=True)
    now_utc = datetime.now(timezone.utc)
    if "expected_arrival_at" not in payload:
        base_ts = _norm_utc(payload.get("order_placed_at")) or now_utc
        payload["expected_arrival_at"] = base_ts + timedelta(days=int(payload.get("eta_days_from_now", 7)))
    else:
        payload["expected_arrival_at"] = _norm_utc(payload["expected_arrival_at"])
    row = PurchaseOrderRecord(tenant_id=auth.tenant_id, **payload)
    db.add(row)
    db.flush()

    sku = db.query(SKURecord).filter_by(tenant_id=auth.tenant_id, sku=row.sku).first()
    sup = db.query(SupplierRecord).filter_by(tenant_id=auth.tenant_id, supplier_code=row.supplier_code).first()
    score_and_persist_po_forecast(
        db=db,
        tenant_id=auth.tenant_id,
        po=row,
        sku=sku,
        sup=sup,
        as_of_ts=row.order_placed_at,
        source="order_placement",
    )
    db.commit()
    db.refresh(row)
    return _serialize_order(row)


@router.put("/v1/orders/{po_number}", tags=["Inventory & Orders CRUD"])
def update_order(
    po_number: str,
    req: OrderUpsertRequest,
    auth: AuthContext = Depends(require_roles("owner", "buyer")),
    db: Session = Depends(get_db),
):
    row = db.query(PurchaseOrderRecord).filter_by(tenant_id=auth.tenant_id, po_number=po_number).first()
    if not row:
        raise HTTPException(status_code=404, detail="PO not found.")
    updates = req.model_dump(exclude={"po_number"}, exclude_none=True)
    for k, v in updates.items():
        setattr(row, k, v)
    if "expected_arrival_at" in updates and updates["expected_arrival_at"] is not None:
        row.expected_arrival_at = _norm_utc(updates["expected_arrival_at"])
    elif "eta_days_from_now" in updates:
        row.expected_arrival_at = datetime.now(timezone.utc) + timedelta(days=int(updates["eta_days_from_now"]))
    db.commit()
    return _serialize_order(row)


@router.get("/v1/audit/master-data", tags=["Risk & Graph"])
def get_master_data_health(
    auth: AuthContext = Depends(require_roles("owner", "buyer", "viewer")),
    db: Session = Depends(get_db),
):
    report = compute_tenant_health(db, auth.tenant_id)
    return {
        "score": report.score,
        "safe_for_autonomy": report.safe_for_autonomy,
        "issue_count": len(report.issues),
        "issues": [asdict(i) for i in report.issues],
    }


@router.get("/v1/graph/blast-radius", tags=["Risk & Graph"])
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


@router.get("/v1/policy", tags=["Policy & RL"])
def read_policy(
    auth: AuthContext = Depends(require_roles("owner", "buyer", "viewer")),
    db: Session = Depends(get_db),
):
    pol = get_or_create_policy(db, auth.tenant_id)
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


@router.put("/v1/policy", tags=["Policy & RL"])
def update_policy(
    req: PolicyUpdateRequest,
    auth: AuthContext = Depends(require_roles("owner")),
    db: Session = Depends(get_db),
):
    pol = get_or_create_policy(db, auth.tenant_id)
    for field_name in (
        "auto_execute_enabled",
        "max_auto_transfer_cost_usd",
        "max_auto_transfer_units",
        "min_signal_confidence",
        "min_data_health_score",
        "budget_cap_usd",
    ):
        val = getattr(req, field_name)
        if val is not None:
            setattr(pol, field_name, val)
    db.commit()
    return read_policy(auth, db)
