"""Workspace policy, bandit persistence, and master-data health helpers."""

from __future__ import annotations

from collections import defaultdict
from typing import Dict, List

from sqlalchemy.orm import Session

from leadlock.drift import DataHealthReport, audit_master_data
from leadlock.feedback import LinUCBBandit

from ..models import AutonomyPolicyRecord, ReceiptRecord, SKURecord, SupplierRecord


def get_or_create_policy(db: Session, tenant_id: str) -> AutonomyPolicyRecord:
    pol = db.query(AutonomyPolicyRecord).filter_by(tenant_id=tenant_id).first()
    if pol is None:
        bandit = LinUCBBandit()
        pol = AutonomyPolicyRecord(tenant_id=tenant_id, bandit_state=bandit.to_state_dict())
        db.add(pol)
        db.commit()
        db.refresh(pol)
    return pol


def load_bandit(pol: AutonomyPolicyRecord) -> LinUCBBandit:
    if pol.bandit_state and "A" in pol.bandit_state:
        return LinUCBBandit.from_state_dict(pol.bandit_state)
    return LinUCBBandit()


def aggregate_po_level_lead_times(receipts: List[ReceiptRecord]) -> Dict[str, List[float]]:
    """Aggregate partial receipts per (supplier_code, po_number) ordered by latest receipt timestamp."""
    by_sup_po: Dict[tuple[str, str], List[ReceiptRecord]] = defaultdict(list)
    for r in receipts:
        by_sup_po[(r.supplier_code, r.po_number)].append(r)

    ordered_by_sup: Dict[str, List[tuple]] = defaultdict(list)
    for (sup_code, _po_num), recs in by_sup_po.items():
        recs.sort(key=lambda x: (x.received_at or x.recorded_at, x.id))
        total_qty = sum(max(1, int(x.quantity_received)) for x in recs)
        weighted_lt = sum(max(1, int(x.quantity_received)) * float(x.actual_lead_days) for x in recs) / float(total_qty)
        completion_ts = recs[-1].received_at or recs[-1].recorded_at
        ordered_by_sup[sup_code].append((completion_ts, recs[-1].id, weighted_lt))

    result: Dict[str, List[float]] = {}
    for sup_code, items in ordered_by_sup.items():
        items.sort(key=lambda t: (t[0], t[1]))
        result[sup_code] = [t[2] for t in items]
    return result


def compute_tenant_health(db: Session, tenant_id: str) -> DataHealthReport:
    sups = db.query(SupplierRecord).filter_by(tenant_id=tenant_id).all()
    skus = db.query(SKURecord).filter_by(tenant_id=tenant_id).all()
    receipts = (
        db.query(ReceiptRecord)
        .filter_by(tenant_id=tenant_id)
        .order_by(ReceiptRecord.received_at.asc(), ReceiptRecord.id.asc())
        .all()
    )

    by_sup = aggregate_po_level_lead_times(receipts)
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
