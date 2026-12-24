"""Core Decision Pipeline Service: Ingestion -> Forecast -> Optimizer -> Critic/Policy -> Outbox Approval/Rollback.

Enforces all P0 decision/execution invariants:
    - Terminal `blocked` state: blocked proposals CANNOT be approved and trigger ZERO ERP writes.
    - Fresh-state revalidation on `decide_proposal`: checks negative quantities, donor inventory,
      MOQ, backup capacity, budget cap, and price changes; reruns CRN Critic when edited or drifted.
    - Exact plan version & signature binding so buyers approve the exact validated plan.
    - Durable transactional outbox for ALL external ERP writes (transfers, split POs, expedites,
      rollbacks): never marks `approved`/`auto_executed` until ERP writeback confirms `ok=True`;
      failed writes transition to `execution_failed` (retryable) rather than stranding `processing`.
"""

from __future__ import annotations

import asyncio
import math
import uuid
from dataclasses import asdict
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

from fastapi import HTTPException
from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from leadlock.connectors import BaseERPConnector
from leadlock.optimizer import (
    MitigationRequest,
    optimize_with_self_healing_critic,
    validate_and_stress_test_plan,
)
from leadlock.parser import parse_supplier_email
from leadlock.policy import AutonomyPolicyConfig, evaluate_policy_gate

from ..models import (
    AutonomyPolicyRecord,
    DecisionProposalRecord,
    ExecutionOutboxRecord,
    InboundSignalRecord,
    PurchaseOrderRecord,
    SKURecord,
    SupplierRecord,
)
from ..schemas import EmailIngestRequest, ProposalDecisionRequest
from .execution import (
    DEFAULT_LEASE_TTL_SECONDS,
    append_decision_trace,
    enqueue_outbox_action,
    execute_outbox_for_proposal,
)
from .forecasting import score_and_persist_po_forecast
from .health import compute_tenant_health, get_or_create_policy, load_bandit

DEFAULT_PROPOSAL_LEASE_SECONDS = 60


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _norm_utc(ts: Optional[datetime]) -> Optional[datetime]:
    if ts is None:
        return None
    return ts if ts.tzinfo is not None else ts.replace(tzinfo=timezone.utc)


def _remaining_eta_days(po: PurchaseOrderRecord, now: Optional[datetime] = None) -> float:
    """Compute live remaining days until expected arrival so order ETAs count down over time."""
    if po.status in ("delivered", "cancelled"):
        return 0.0
    ref_now = _norm_utc(now) or _utcnow()
    if po.expected_arrival_at is not None:
        arrival_at = _norm_utc(po.expected_arrival_at)
    else:
        base = _norm_utc(po.order_placed_at) or _norm_utc(po.created_at) or ref_now
        arrival_at = base + timedelta(days=int(po.eta_days_from_now or 0))
    return (arrival_at - ref_now).total_seconds() / 86400.0  # type: ignore[operator]


def _get_active_backup_orders(
    db: Session,
    tenant_id: str,
    po: PurchaseOrderRecord,
) -> List[PurchaseOrderRecord]:
    """Return open/in-transit backup mitigation POs already ordered for this parent PO."""
    return (
        db.query(PurchaseOrderRecord)
        .filter(
            PurchaseOrderRecord.tenant_id == tenant_id,
            PurchaseOrderRecord.parent_po_number == po.po_number,
            PurchaseOrderRecord.status.notin_(["delivered", "cancelled"]),
        )
        .order_by(PurchaseOrderRecord.id.asc())
        .all()
    )


def _build_mitigation_request_from_live_state(
    po: PurchaseOrderRecord,
    sku: Optional[SKURecord],
    pol_row: AutonomyPolicyRecord,
    effective_eta: float,
    conformal_upper: float,
    orig_remaining_qty: float,
    risk_multiplier: float,
    active_backup_qty: float = 0.0,
) -> Tuple[MitigationRequest, str, Optional[str], Dict[str, Any]]:
    """Construct a fresh MitigationRequest from current live DB records."""
    target_wh = po.target_warehouse
    balances = dict((sku.warehouse_balances or {}) if sku else {})
    physical_target_stock = float(balances.get(target_wh, sku.current_stock if sku else 0))
    effective_target_stock = physical_target_stock + max(0.0, float(active_backup_qty))

    donor_wh: Optional[str] = None
    donor_stock = 0.0
    for wh_name, wh_qty in balances.items():
        if wh_name != target_wh and float(wh_qty) > donor_stock:
            donor_wh = wh_name
            donor_stock = float(wh_qty)

    daily_dem = float(sku.daily_demand if sku else 8.0)
    unit_cost = float(sku.unit_cost if sku else po.unit_price)
    stockout_cost = float(sku.stockout_cost_per_unit if sku else unit_cost * 2.2)
    backups = (sku.backup_suppliers or []) if sku else []
    backup = backups[0] if backups else {}

    req = MitigationRequest(
        sku=po.sku,
        order_number=po.po_number,
        target_warehouse=target_wh,
        donor_warehouse=donor_wh,
        target_stock=effective_target_stock,
        donor_stock=donor_stock,
        donor_min_reserve=max(10.0, daily_dem * 1.5),
        orig_remaining_qty=max(0.0, orig_remaining_qty),
        orig_eta_days=max(1.0, effective_eta),
        conformal_delay_upper=max(conformal_upper, 2.0),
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
        risk_aversion_multiplier=risk_multiplier,
    )
    snapshot = {
        "target_warehouse": target_wh,
        "donor_warehouse": donor_wh,
        "target_stock": physical_target_stock,
        "active_backup_qty": max(0.0, float(active_backup_qty)),
        "effective_target_stock": effective_target_stock,
        "donor_stock": donor_stock,
        "donor_min_reserve": req.donor_min_reserve,
        "unit_cost": unit_cost,
        "po_unit_price": float(po.unit_price),
        "stockout_cost_per_unit": stockout_cost,
        "daily_demand": daily_dem,
        "orig_remaining_qty": req.orig_remaining_qty,
        "effective_eta": req.orig_eta_days,
        "conformal_delay_upper": req.conformal_delay_upper,
        "budget_cap_usd": req.budget_cap_usd,
        "backup_supplier": backup,
    }
    return req, target_wh, donor_wh, snapshot


def _policy_config_from_row(pol_row: AutonomyPolicyRecord) -> AutonomyPolicyConfig:
    return AutonomyPolicyConfig(
        auto_execute_enabled=pol_row.auto_execute_enabled,
        max_auto_transfer_cost_usd=pol_row.max_auto_transfer_cost_usd,
        max_auto_transfer_units=pol_row.max_auto_transfer_units,
        min_signal_confidence=pol_row.min_signal_confidence,
        min_data_health_score=pol_row.min_data_health_score,
    )


async def ingest_email_and_propose(
    db: Session,
    tenant_id: str,
    actor_email: str,
    req: EmailIngestRequest,
    connector_override: Optional[BaseERPConnector] = None,
    now_fn: Callable[[], datetime] = _utcnow,
) -> Dict[str, Any]:
    """Full Neuro-Symbolic Pipeline: Parse -> PIT Forecast -> MILP -> CRN Critic -> Policy Gate -> Outbox."""
    idem_key = (req.idempotency_key or str(uuid.uuid4())).strip()
    existing_sig = (
        db.query(InboundSignalRecord)
        .filter_by(tenant_id=tenant_id, idempotency_key=idem_key)
        .first()
    )
    if existing_sig:
        return {"idempotent_replay": True, "signal_id": existing_sig.id, "parsed": existing_sig.parsed_json}

    now_utc = now_fn()
    open_pos = db.query(PurchaseOrderRecord).filter_by(tenant_id=tenant_id).all()
    known_po_map = {}
    for po_item in open_pos:
        rem_days = max(0, int(math.ceil(_remaining_eta_days(po_item, now_utc))))
        known_po_map[po_item.po_number] = {
            "unit_price": po_item.unit_price,
            "quantity": po_item.quantity,
            "sku": po_item.sku,
            "expected_delivery": (now_utc.date() + timedelta(days=rem_days)).isoformat(),
        }

    parsed = parse_supplier_email(
        req.raw_text,
        known_open_pos=known_po_map,
        prefer_llm=req.prefer_llm,
        reference_date=now_utc.date(),
    )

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

    # Short-circuit emails referencing already delivered or already cancelled orders
    if po.status in ("delivered", "cancelled") or po.received_quantity >= po.quantity:
        return {
            "signal_id": sig_row.id,
            "proposal_id": None,
            "proposal": None,
            "po_status": po.status,
            "status": f"ignored_po_{po.status}",
            "parsed": parsed.model_dump(),
            "message": f"PO {po.po_number} is already {po.status}; no mitigation proposal created.",
        }

    sku = db.query(SKURecord).filter_by(tenant_id=tenant_id, sku=po.sku).first()
    sup = db.query(SupplierRecord).filter_by(tenant_id=tenant_id, supplier_code=po.supplier_code).first()
    pol_row = get_or_create_policy(db, tenant_id)
    bandit = load_bandit(pol_row)

    # Check active mitigation orders & pending proposals for this PO to prevent duplicate purchases
    active_backup_pos = _get_active_backup_orders(db, tenant_id, po)
    active_backup_qty = sum(max(0, int(b.quantity) - int(b.received_quantity)) for b in active_backup_pos)
    existing_open_props = (
        db.query(DecisionProposalRecord)
        .filter(
            DecisionProposalRecord.tenant_id == tenant_id,
            DecisionProposalRecord.po_number == po.po_number,
            DecisionProposalRecord.status.in_(["pending_approval", "processing"]),
        )
        .order_by(DecisionProposalRecord.id.desc())
        .all()
    )
    warnings: List[str] = []
    if active_backup_pos:
        po_nums = ", ".join(b.po_number for b in active_backup_pos)
        warnings.append(
            f"Active backup purchase order(s) ({po_nums}) already cover {active_backup_qty} units for {po.po_number}."
        )
    if existing_open_props:
        prop_ids = ", ".join(f"#{p.id}" for p in existing_open_props[:5])
        warnings.append(
            f"Open pending proposal(s) ({prop_ids}) already exist for {po.po_number}; review before approving duplicates."
        )

    # 1. Unified Point-in-Time Forecast (offloaded to threadpool; freezes v1 baseline or versions email rescore)
    delay_pred, feat_input = await asyncio.to_thread(
        score_and_persist_po_forecast, db, tenant_id, po, sku, sup, now_utc, "supplier_email_rescore"
    )

    daily_dem = float(sku.daily_demand if sku else 8.0)
    unit_cost = float(sku.unit_cost if sku else po.unit_price)
    stockout_cost = float(sku.stockout_cost_per_unit if sku else unit_cost * 2.2)
    balances = dict((sku.warehouse_balances or {}) if sku else {})
    target_stock = float(balances.get(po.target_warehouse, sku.current_stock if sku else 0))
    days_of_stock = (target_stock + active_backup_qty) / max(daily_dem, 0.1)

    live_remaining_eta = max(0.0, _remaining_eta_days(po, now_utc))
    is_cancellation = parsed.event_type == "cancellation"
    if is_cancellation:
        # Plan full replacement over a fresh lead-time cycle (zero original units arriving);
        # leave the PO live until a buyer explicitly approves the cancellation proposal.
        orig_rem = 0.0
        effective_eta = max(float(po.scheduled_days) + live_remaining_eta, float(po.scheduled_days) * 1.25, 19.0)
    else:
        effective_eta = max(1.0, live_remaining_eta + float(parsed.eta_slip_days))
        orig_rem = float(
            parsed.delayed_remaining_qty
            if parsed.delayed_remaining_qty is not None
            else max(0, po.quantity - po.received_quantity - (parsed.partial_shipped_qty or 0))
        )

    context = bandit.build_context(
        unit_cost=unit_cost,
        stockout_cost_per_unit=stockout_cost,
        supplier_cusum=float(sup.cusum_stat if sup else 0.0),
        days_of_stock=days_of_stock,
        conformal_delay_upper=max(delay_pred.p90_upper_conformal_days, float(parsed.eta_slip_days) * 0.4),
    )
    arm = bandit.select_arm(context, explore=True)

    # Count only active backup POs arriving before the original PO's effective arrival (or any active backup on cancellation)
    helpful_backup_qty = sum(
        max(0, int(b.quantity) - int(b.received_quantity))
        for b in active_backup_pos
        if is_cancellation or max(0.0, _remaining_eta_days(b, now_utc)) <= effective_eta
    )

    m_req, target_wh, donor_wh, input_snapshot = _build_mitigation_request_from_live_state(
        po=po,
        sku=sku,
        pol_row=pol_row,
        effective_eta=effective_eta,
        conformal_upper=max(delay_pred.p90_upper_conformal_days, 2.0),
        orig_remaining_qty=orig_rem,
        risk_multiplier=arm.risk_multiplier,
        active_backup_qty=float(helpful_backup_qty),
    )
    input_snapshot["signal_confidence"] = parsed.extraction_confidence
    input_snapshot["price_delta_usd"] = parsed.unit_price_delta
    input_snapshot["signal_event_type"] = parsed.event_type
    input_snapshot["live_remaining_eta_days"] = round(live_remaining_eta, 3)
    input_snapshot["feature_input"] = asdict(feat_input)

    # 2. Exact MILP + CRN 3-Scenario Self-Healing Critic (GIL-free Rust kernel in worker thread)
    plan = await asyncio.to_thread(optimize_with_self_healing_critic, m_req, n_rollouts=3000)

    # 3. Deterministic Symbolic Policy Gate (with terminal BLOCKED state & per-action permissions)
    health_report = compute_tenant_health(db, tenant_id)
    pol_cfg = _policy_config_from_row(pol_row)
    verdict = evaluate_policy_gate(
        plan=plan,
        policy=pol_cfg,
        signal_confidence=parsed.extraction_confidence,
        price_delta_usd=parsed.unit_price_delta,
        data_health_score=health_report.score,
        supplier_forced_review=(sup.rejections_count >= 2) if sup else False,
        plan_version=1,
        supplier_cancellation=is_cancellation,
    )

    if verdict.tier == "BLOCKED":
        status_val = "blocked"
        exec_status = "blocked"
    elif verdict.requires_human_approval:
        status_val = "pending_approval"
        exec_status = "not_started"
    else:
        status_val = "auto_executed"
        exec_status = "completed"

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
        plan_version=1,
        plan_json=plan_dict,
        input_snapshot_json=input_snapshot,
        critic_verdict=plan.critic_verdict,
        critic_trace=plan.critic_trace,
        policy_tier=verdict.tier,
        policy_reasons=verdict.reasons,
        action_permissions=verdict.action_permissions,
        approval_signature=verdict.approval_signature,
        status=status_val,
        execution_status=exec_status,
        erp_writeback_log=[],
        expected_savings_usd=plan.expected_savings_usd,
    )
    db.add(proposal)
    db.commit()
    db.refresh(proposal)

    # 4. Execute Tier-0 auto-executable transfer strictly through the Durable Outbox
    writebacks: List[Dict[str, Any]] = []
    if verdict.auto_execute_transfer and plan.transfer_qty > 0 and donor_wh and verdict.tier != "BLOCKED":
        outbox_item = enqueue_outbox_action(
            db=db,
            tenant_id=tenant_id,
            proposal_id=proposal.id,
            action_type="warehouse_transfer",
            connector_mode=req.connector,
            idempotency_key=f"tr-{idem_key}",
            payload={
                "sku": po.sku,
                "source_warehouse": donor_wh,
                "dest_warehouse": target_wh,
                "quantity": int(plan.transfer_qty),
            },
        )
        db.commit()
        ok, writebacks = await execute_outbox_for_proposal(
            db, proposal, [outbox_item], connector_override=connector_override
        )
        if not ok:
            proposal.execution_status = "failed_retryable"
            if proposal.status == "auto_executed":
                proposal.status = "execution_failed"
            db.commit()
        else:
            proposal.execution_status = "completed" if not verdict.requires_human_approval else "partial_transfer_completed"
            db.commit()

    append_decision_trace(
        db=db,
        tenant_id=tenant_id,
        proposal_id=proposal.id,
        stage="proposal_created",
        actor_email=actor_email,
        model_version=delay_pred.model_version,
        feature_schema_version=delay_pred.feature_schema_version,
        input_snapshot=input_snapshot,
        constraints_snapshot={
            "constraint_violations": plan.constraint_violations,
            "risk_threshold_breaches": plan.risk_threshold_breaches,
            "critic_verdict": plan.critic_verdict,
            "policy_tier": verdict.tier,
            "action_permissions": verdict.action_permissions,
            "master_data_health_score": health_report.score,
        },
        proposal_snapshot={
            "plan_version": proposal.plan_version,
            "approval_signature": proposal.approval_signature,
            "transfer_qty": plan.transfer_qty,
            "split_qty": plan.split_qty,
            "expedite": plan.expedite,
            "direct_action_cost_usd": plan.direct_action_cost_usd,
        },
        erp_result={"writebacks": writebacks},
    )
    db.commit()

    return {
        "signal_id": sig_row.id,
        "proposal_id": proposal.id,
        "status": proposal.status,
        "po_status": po.status,
        "plan_version": proposal.plan_version,
        "parsed": parsed.model_dump(),
        "conformal_forecast": asdict(delay_pred),
        "bandit_arm": {"index": arm.index, "name": arm.name, "risk_multiplier": arm.risk_multiplier},
        "mitigation_plan": plan_dict,
        "policy_verdict": asdict(verdict),
        "erp_writebacks": writebacks,
        "master_data_health_score": health_report.score,
        "existing_mitigation_orders": [
            {"po_number": b.po_number, "quantity": b.quantity, "status": b.status} for b in active_backup_pos
        ],
        "existing_open_proposals": [p.id for p in existing_open_props],
        "warnings": warnings,
    }


async def revalidate_and_decide_proposal(
    db: Session,
    tenant_id: str,
    actor_email: str,
    proposal_id: int,
    req: ProposalDecisionRequest,
    connector_override: Optional[BaseERPConnector] = None,
    lease_ttl_seconds: int = DEFAULT_PROPOSAL_LEASE_SECONDS,
    now_fn: Callable[[], datetime] = _utcnow,
) -> Dict[str, Any]:
    """Approve / Edit / Reject with terminal BLOCKED enforcement, fresh-state revalidation, lease recovery & durable outbox."""
    prop = db.query(DecisionProposalRecord).filter_by(id=proposal_id, tenant_id=tenant_id).first()
    if not prop:
        raise HTTPException(status_code=404, detail="Proposal not found")

    # 1. Terminal BLOCKED state: NEVER allow approval (zero external writes!)
    if prop.status == "blocked" or prop.policy_tier == "BLOCKED" or prop.critic_verdict == "BLOCKED":
        if req.decision == "approved":
            append_decision_trace(
                db=db,
                tenant_id=tenant_id,
                proposal_id=prop.id,
                stage="approval_rejected_blocked",
                actor_email=actor_email,
                approval_snapshot={"decision": req.decision, "blocked": True},
            )
            db.commit()
            raise HTTPException(
                status_code=409,
                detail="Cannot approve a BLOCKED proposal; hard constraints or Critic limits were violated.",
            )

    # 2. Fast-path idempotent replay for already-finalized proposals
    if prop.status in ("approved", "rejected", "rolled_back"):
        return {"idempotent_replay": True, "proposal_id": prop.id, "status": prop.status}

    # 3. Validate negative edited quantities up front before claiming or writing anything
    if (req.edited_transfer_qty is not None and req.edited_transfer_qty < 0) or (
        req.edited_split_qty is not None and req.edited_split_qty < 0
    ):
        raise HTTPException(status_code=422, detail="Edited quantities cannot be negative.")

    # 4. Version / signature binding check (prevents stale UI approving an outdated plan!)
    if req.expected_plan_version is not None and req.expected_plan_version != prop.plan_version:
        raise HTTPException(
            status_code=409,
            detail=f"Plan version mismatch (expected {req.expected_plan_version}, current {prop.plan_version}). Refresh and review before approving.",
        )
    if req.expected_approval_signature and req.expected_approval_signature != prop.approval_signature:
        raise HTTPException(
            status_code=409,
            detail="Approval signature does not match the current validated plan.",
        )

    # 5. Atomic Compare-And-Swap claim with lease TTL (reclaims crashed/expired `processing` rows too)
    claim_now = now_fn()
    lease_expires = claim_now + timedelta(seconds=max(1, int(lease_ttl_seconds)))
    claimable_statuses = ["pending_approval", "auto_executed", "execution_failed"]
    if req.decision == "rejected":
        claimable_statuses.append("blocked")

    claimed = (
        db.query(DecisionProposalRecord)
        .filter(
            DecisionProposalRecord.id == proposal_id,
            DecisionProposalRecord.tenant_id == tenant_id,
            or_(
                DecisionProposalRecord.status.in_(claimable_statuses),
                and_(
                    DecisionProposalRecord.status == "processing",
                    or_(
                        DecisionProposalRecord.processing_lease_expires_at.is_(None),
                        DecisionProposalRecord.processing_lease_expires_at <= claim_now,
                    ),
                ),
            ),
        )
        .update(
            {
                "status": "processing",
                "processing_started_at": claim_now,
                "processing_lease_expires_at": lease_expires,
            },
            synchronize_session=False,
        )
    )
    db.commit()

    if claimed == 0:
        prop = db.query(DecisionProposalRecord).filter_by(id=proposal_id, tenant_id=tenant_id).first()
        return {"idempotent_replay": True, "proposal_id": proposal_id, "status": prop.status if prop else "processing"}

    # Re-fetch claimed proposal under fresh session view
    prop = db.query(DecisionProposalRecord).filter_by(id=proposal_id, tenant_id=tenant_id).first()
    prior_status = "pending_approval" if prop.policy_tier != "TIER_0_AUTO" else "auto_executed"

    try:
        plan = dict(prop.plan_json or {})
        snap = dict(prop.input_snapshot_json or {})
        sup = db.query(SupplierRecord).filter_by(tenant_id=tenant_id, supplier_code=prop.supplier_code).first()
        sku = db.query(SKURecord).filter_by(tenant_id=tenant_id, sku=prop.sku).first()
        po = db.query(PurchaseOrderRecord).filter_by(tenant_id=tenant_id, po_number=prop.po_number).first()
        pol_row = get_or_create_policy(db, tenant_id)

        # 6. Rejection path
        if req.decision == "rejected":
            prop.status = "rejected"
            prop.execution_status = "not_started"
            prop.processing_lease_expires_at = None
            if sup:
                sup.rejections_count += 1
            bandit = load_bandit(pol_row)
            if prop.bandit_context:
                bandit.update(prop.bandit_arm_index, prop.bandit_context, reward=-0.5)
                pol_row.bandit_state = bandit.to_state_dict()
            append_decision_trace(
                db=db,
                tenant_id=tenant_id,
                proposal_id=prop.id,
                stage="rejection",
                actor_email=actor_email,
                approval_snapshot={"decision": "rejected"},
            )
            db.commit()
            return {"proposal_id": prop.id, "status": prop.status, "edited": False, "erp_writebacks": prop.erp_writeback_log}

        # 7. Approval path: ALWAYS reconstruct & revalidate against fresh live state!
        edited = any(v is not None for v in (req.edited_transfer_qty, req.edited_split_qty, req.edited_expedite))
        orig_tr = int(plan.get("transfer_qty", 0))
        orig_sp = int(plan.get("split_qty", 0))
        orig_exp = bool(plan.get("expedite", False))

        cand_tr = int(req.edited_transfer_qty) if req.edited_transfer_qty is not None else orig_tr
        cand_sp = int(req.edited_split_qty) if req.edited_split_qty is not None else orig_sp
        cand_exp = bool(req.edited_expedite) if req.edited_expedite is not None else orig_exp

        # Check if a warehouse transfer already succeeded in the outbox for this proposal
        existing_tr_outbox = (
            db.query(ExecutionOutboxRecord)
            .filter_by(tenant_id=tenant_id, proposal_id=prop.id, action_type="warehouse_transfer", status="succeeded")
            .first()
        )
        if existing_tr_outbox and cand_tr != orig_tr:
            prop.status = prior_status
            prop.processing_lease_expires_at = None
            db.commit()
            raise HTTPException(
                status_code=409,
                detail="Cannot edit transfer_qty after warehouse transfer has already executed; rollback first.",
            )

        if po is None:
            prop.status = prior_status
            prop.processing_lease_expires_at = None
            db.commit()
            raise HTTPException(status_code=404, detail=f"Associated PO {prop.po_number} no longer exists.")

        # Guard against approving duplicate backup purchases when another proposal already ordered backup stock
        if cand_sp > 0:
            live_backups = _get_active_backup_orders(db, tenant_id, po)
            other_backups = [b for b in live_backups if b.source_proposal_id != prop.id]
            live_other_backup_qty = sum(max(0, int(b.quantity) - int(b.received_quantity)) for b in other_backups)
            snap_backup_qty = float(snap.get("active_backup_qty", 0.0))
            if live_other_backup_qty > snap_backup_qty:
                po_nums = ", ".join(b.po_number for b in other_backups)
                prop.status = prior_status
                prop.processing_lease_expires_at = None
                append_decision_trace(
                    db=db,
                    tenant_id=tenant_id,
                    proposal_id=prop.id,
                    stage="revalidation_duplicate_backup_blocked",
                    actor_email=actor_email,
                    input_snapshot={"existing_backup_orders": po_nums, "live_other_backup_qty": live_other_backup_qty},
                )
                db.commit()
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"Active backup order(s) ({po_nums}) already cover {live_other_backup_qty} units for "
                        f"{po.po_number}. Refresh before approving another backup purchase."
                    ),
                )

        is_cancelled_po = po.status == "cancelled" or snap.get("signal_event_type") == "cancellation"
        fresh_orig_rem = 0.0 if is_cancelled_po else float(max(0, po.quantity - po.received_quantity))
        fresh_eta = float(snap.get("effective_eta", max(1.0, _remaining_eta_days(po, claim_now))))

        fresh_req, target_wh, donor_wh, fresh_snap = _build_mitigation_request_from_live_state(
            po=po,
            sku=sku,
            pol_row=pol_row,
            effective_eta=fresh_eta,
            conformal_upper=float(snap.get("conformal_delay_upper", max(po.conformal_p90_delay or 2.0, 2.0))),
            orig_remaining_qty=fresh_orig_rem,
            risk_multiplier=1.0,
        )

        # Detect price drift since proposal creation -> require explicit re-confirmation of new version!
        old_unit_cost = float(snap.get("unit_cost", fresh_snap["unit_cost"]))
        old_po_price = float(snap.get("po_unit_price", fresh_snap["po_unit_price"]))
        old_backup_delta = float((snap.get("backup_supplier") or {}).get("unit_cost_delta", fresh_req.backup_unit_cost_delta))
        price_changed = (
            abs(fresh_snap["unit_cost"] - old_unit_cost) > 0.01
            or abs(fresh_snap["po_unit_price"] - old_po_price) > 0.01
            or abs(fresh_req.backup_unit_cost_delta - old_backup_delta) > 0.01
        )

        # If transfer already ran, validate remaining pending actions against current live state without double-charging donor stock
        validate_tr = 0 if existing_tr_outbox else cand_tr
        donor_reserve_used = float(plan.get("donor_min_reserve_applied", fresh_req.donor_min_reserve))

        revalidated = await asyncio.to_thread(
            validate_and_stress_test_plan,
            fresh_req,
            transfer_qty=validate_tr,
            split_qty=cand_sp,
            expedite=cand_exp,
            donor_reserve_override=max(fresh_req.donor_min_reserve, donor_reserve_used),
            n_rollouts=1500,
        )

        health_report = compute_tenant_health(db, tenant_id)
        reval_verdict = evaluate_policy_gate(
            plan=revalidated,
            policy=_policy_config_from_row(pol_row),
            signal_confidence=float(snap.get("signal_confidence", 1.0)),
            price_delta_usd=float(snap.get("price_delta_usd", 0.0)),
            data_health_score=health_report.score,
            supplier_forced_review=(sup.rejections_count >= 2) if sup else False,
            plan_version=prop.plan_version + (1 if (edited or price_changed) else 0),
            supplier_cancellation=(snap.get("signal_event_type") == "cancellation"),
        )

        if revalidated.constraint_violations or reval_verdict.tier == "BLOCKED":
            # Revert claim back to pending_approval (or blocked if unedited plan became invalid) — ZERO external writes!
            prop.status = prior_status if edited else "blocked"
            prop.processing_lease_expires_at = None
            if not edited:
                prop.policy_tier = "BLOCKED"
                prop.critic_verdict = "BLOCKED"
                prop.execution_status = "blocked"
            append_decision_trace(
                db=db,
                tenant_id=tenant_id,
                proposal_id=prop.id,
                stage="revalidation_rejected",
                actor_email=actor_email,
                input_snapshot=fresh_snap,
                constraints_snapshot={
                    "constraint_violations": revalidated.constraint_violations,
                    "risk_threshold_breaches": revalidated.risk_threshold_breaches,
                    "critic_verdict": revalidated.critic_verdict,
                },
                proposal_snapshot={"transfer_qty": cand_tr, "split_qty": cand_sp, "expedite": cand_exp},
            )
            db.commit()
            raise HTTPException(
                status_code=409,
                detail={
                    "message": "Plan failed fresh-state revalidation; no ERP writes were executed.",
                    "constraint_violations": revalidated.constraint_violations,
                    "risk_threshold_breaches": revalidated.risk_threshold_breaches,
                    "critic_verdict": revalidated.critic_verdict,
                },
            )

        if price_changed and not req.confirm_price_change:
            # Bump plan_version and persist updated pricing/signature so buyer explicitly approves the exact new cost!
            prop.plan_version += 1
            prop.input_snapshot_json = {**snap, **fresh_snap}
            updated_plan_dict = asdict(revalidated)
            updated_plan_dict["transfer_qty"] = cand_tr
            updated_plan_dict["target_warehouse"] = target_wh
            updated_plan_dict["donor_warehouse"] = donor_wh
            prop.plan_json = updated_plan_dict
            prop.approval_signature = reval_verdict.approval_signature
            prop.status = prior_status
            prop.processing_lease_expires_at = None
            append_decision_trace(
                db=db,
                tenant_id=tenant_id,
                proposal_id=prop.id,
                stage="revalidation_price_changed",
                actor_email=actor_email,
                input_snapshot=fresh_snap,
                proposal_snapshot={
                    "new_plan_version": prop.plan_version,
                    "new_approval_signature": prop.approval_signature,
                    "old_unit_cost": old_unit_cost,
                    "new_unit_cost": fresh_snap["unit_cost"],
                },
            )
            db.commit()
            raise HTTPException(
                status_code=409,
                detail={
                    "message": "Pricing changed since proposal creation. Review updated cost and re-approve with confirm_price_change=true.",
                    "new_plan_version": prop.plan_version,
                    "new_approval_signature": prop.approval_signature,
                    "new_direct_action_cost_usd": revalidated.direct_action_cost_usd,
                },
            )

        # 8. Persist validated plan version & enqueue all approved ERP actions into the Durable Outbox
        if edited or price_changed:
            prop.plan_version += 1
        validated_plan_dict = asdict(revalidated)
        validated_plan_dict["transfer_qty"] = cand_tr
        validated_plan_dict["target_warehouse"] = target_wh
        validated_plan_dict["donor_warehouse"] = donor_wh

        prop.edited_by_human = prop.edited_by_human or edited
        prop.plan_json = validated_plan_dict
        prop.input_snapshot_json = {**snap, **fresh_snap}
        prop.critic_verdict = revalidated.critic_verdict
        prop.approval_signature = reval_verdict.approval_signature
        prop.approved_plan_signature = reval_verdict.approval_signature
        prop.execution_status = "pending_outbox"

        outbox_batch: List[ExecutionOutboxRecord] = []
        if cand_tr > 0 and not existing_tr_outbox and donor_wh:
            outbox_batch.append(
                enqueue_outbox_action(
                    db=db,
                    tenant_id=tenant_id,
                    proposal_id=prop.id,
                    action_type="warehouse_transfer",
                    connector_mode=req.connector,
                    idempotency_key=f"approve-tr-{prop.id}-v{prop.plan_version}",
                    payload={
                        "sku": prop.sku,
                        "source_warehouse": donor_wh,
                        "dest_warehouse": target_wh,
                        "quantity": cand_tr,
                    },
                )
            )

        if cand_sp > 0 and sku and sku.backup_suppliers:
            b = sku.backup_suppliers[0]
            lead_days = max(1, int(b.get("lead_time_days", 6)))
            eta_iso = (claim_now.date() + timedelta(days=lead_days)).isoformat()
            outbox_batch.append(
                enqueue_outbox_action(
                    db=db,
                    tenant_id=tenant_id,
                    proposal_id=prop.id,
                    action_type="split_po",
                    connector_mode=req.connector,
                    idempotency_key=f"split-{prop.id}",
                    payload={
                        "sku": prop.sku,
                        "parent_po_number": prop.po_number,
                        "target_warehouse": target_wh,
                        "backup_supplier_id": b["supplier_id"],
                        "quantity": cand_sp,
                        "lead_time_days": lead_days,
                        "unit_price": round(float(sku.unit_cost) + float(b.get("unit_cost_delta", 3.0)), 2),
                        "expected_delivery_iso": eta_iso,
                    },
                )
            )

        if cand_exp:
            new_eta_iso = (
                claim_now.date()
                + timedelta(days=max(1, int(round(fresh_req.orig_eta_days - fresh_req.expedite_days_saved))))
            ).isoformat()
            outbox_batch.append(
                enqueue_outbox_action(
                    db=db,
                    tenant_id=tenant_id,
                    proposal_id=prop.id,
                    action_type="update_eta",
                    connector_mode=req.connector,
                    idempotency_key=f"expedite-{prop.id}",
                    payload={
                        "po_number": prop.po_number,
                        "new_expected_delivery_iso": new_eta_iso,
                        "notes": f"Expedite approved by {actor_email} (proposal #{prop.id})",
                    },
                )
            )

        db.commit()

        # 9. Dispatch outbox actions — NEVER mark `approved` unless ALL confirmed `ok=True`!
        all_ok, writebacks = await execute_outbox_for_proposal(
            db, prop, outbox_batch, connector_override=connector_override
        )

        if all_ok:
            prop.status = "approved"
            prop.execution_status = "completed"
            _apply_approved_cancellation(db, tenant_id, prop)
        else:
            prop.status = "execution_failed"
            prop.execution_status = "failed_retryable"
        prop.processing_lease_expires_at = None

        append_decision_trace(
            db=db,
            tenant_id=tenant_id,
            proposal_id=prop.id,
            stage="approval_executed" if all_ok else "execution_failed",
            actor_email=actor_email,
            input_snapshot=fresh_snap,
            constraints_snapshot={
                "constraint_violations": revalidated.constraint_violations,
                "risk_threshold_breaches": revalidated.risk_threshold_breaches,
                "critic_verdict": revalidated.critic_verdict,
            },
            proposal_snapshot={
                "plan_version": prop.plan_version,
                "transfer_qty": cand_tr,
                "split_qty": cand_sp,
                "expedite": cand_exp,
                "direct_action_cost_usd": revalidated.direct_action_cost_usd,
            },
            approval_snapshot={
                "decision": "approved",
                "edited": edited,
                "approved_plan_signature": prop.approved_plan_signature,
            },
            erp_result={"all_ok": all_ok, "writebacks": writebacks},
        )
        db.commit()

        return {
            "proposal_id": prop.id,
            "status": prop.status,
            "execution_status": prop.execution_status,
            "plan_version": prop.plan_version,
            "approved_plan_signature": prop.approved_plan_signature,
            "edited": edited,
            "erp_writebacks": writebacks,
        }
    except HTTPException:
        raise
    except Exception as exc:
        # Never strand a proposal in `processing` when an unexpected error happens after claim!
        db.rollback()
        stranded = db.query(DecisionProposalRecord).filter_by(id=proposal_id, tenant_id=tenant_id).first()
        if stranded is not None and stranded.status == "processing":
            has_outbox = (
                db.query(ExecutionOutboxRecord)
                .filter_by(tenant_id=tenant_id, proposal_id=proposal_id)
                .first()
                is not None
            )
            if has_outbox:
                stranded.status = "execution_failed"
                stranded.execution_status = "failed_retryable"
            else:
                stranded.status = prior_status
                stranded.execution_status = "not_started"
            stranded.processing_lease_expires_at = None
            append_decision_trace(
                db=db,
                tenant_id=tenant_id,
                proposal_id=proposal_id,
                stage="processing_error_recovered",
                actor_email=actor_email,
                erp_result={"error": f"{type(exc).__name__}: {exc}", "recovered_status": stranded.status},
            )
            db.commit()
        raise


def _apply_approved_cancellation(db: Session, tenant_id: str, prop: DecisionProposalRecord) -> None:
    """Cancel the PO only when an approved cancellation proposal finishes execution; never overwrite delivered POs."""
    if not prop.approved_plan_signature:
        return
    if (prop.input_snapshot_json or {}).get("signal_event_type") != "cancellation":
        return
    po = db.query(PurchaseOrderRecord).filter_by(tenant_id=tenant_id, po_number=prop.po_number).first()
    if po is not None and po.status != "delivered":
        po.status = "cancelled"


def _proposal_has_rollback(all_outbox: List[ExecutionOutboxRecord]) -> bool:
    return any(it.action_type == "rollback_transfer" for it in all_outbox)


async def retry_proposal_execution(
    db: Session,
    tenant_id: str,
    actor_email: str,
    proposal_id: int,
    connector_override: Optional[BaseERPConnector] = None,
    lease_ttl_seconds: int = DEFAULT_LEASE_TTL_SECONDS,
    now_fn: Callable[[], datetime] = _utcnow,
) -> Dict[str, Any]:
    """Reconcile & retry pending/failed_retryable/expired outbox actions and recover stranded processing proposals."""
    prop = db.query(DecisionProposalRecord).filter_by(id=proposal_id, tenant_id=tenant_id).first()
    if not prop:
        raise HTTPException(status_code=404, detail="Proposal not found.")
    if prop.status == "blocked":
        raise HTTPException(status_code=409, detail="Cannot retry a BLOCKED proposal.")
    if prop.status == "rejected":
        raise HTTPException(status_code=409, detail="Cannot retry a rejected proposal.")

    now_utc = now_fn()
    all_outbox = (
        db.query(ExecutionOutboxRecord)
        .filter_by(tenant_id=tenant_id, proposal_id=proposal_id)
        .order_by(ExecutionOutboxRecord.id.asc())
        .all()
    )
    outbox_items = [it for it in all_outbox if it.status in ("pending", "failed_retryable", "in_flight")]
    is_rollback = _proposal_has_rollback(all_outbox) or prop.status == "rolling_back"

    # Recover proposals stranded in `processing` or `rolling_back` when no pending outbox work remains
    if not outbox_items:
        if prop.status in ("processing", "rolling_back"):
            lease_exp = _norm_utc(prop.processing_lease_expires_at)
            if lease_exp is not None and lease_exp > now_utc:
                return {
                    "proposal_id": prop.id,
                    "status": prop.status,
                    "execution_status": prop.execution_status,
                    "in_flight_rejected": True,
                    "retried_count": 0,
                    "erp_writebacks": prop.erp_writeback_log,
                }
            if all_outbox and all(it.status == "succeeded" for it in all_outbox):
                if is_rollback:
                    prop.status = "rolled_back"
                    prop.execution_status = "rolled_back"
                else:
                    prop.status = "approved" if prop.approved_plan_signature else "auto_executed"
                    prop.execution_status = "completed"
                    if prop.status == "approved":
                        _apply_approved_cancellation(db, tenant_id, prop)
            else:
                prop.status = "pending_approval" if prop.policy_tier != "TIER_0_AUTO" else "auto_executed"
                prop.execution_status = "not_started"
            prop.processing_lease_expires_at = None
            append_decision_trace(
                db=db,
                tenant_id=tenant_id,
                proposal_id=prop.id,
                stage="stuck_proposal_recovered",
                actor_email=actor_email,
                erp_result={"recovered_status": prop.status},
            )
            db.commit()
        return {
            "proposal_id": prop.id,
            "status": prop.status,
            "execution_status": prop.execution_status,
            "retried_count": 0,
            "erp_writebacks": prop.erp_writeback_log,
        }

    all_ok, writebacks = await execute_outbox_for_proposal(
        db,
        prop,
        outbox_items,
        connector_override=connector_override,
        lease_ttl_seconds=lease_ttl_seconds,
        now_fn=now_fn,
    )
    in_flight_rejected = any(w.get("in_flight_rejected") for w in writebacks[-len(outbox_items) :])

    if all_ok:
        if is_rollback:
            prop.status = "rolled_back"
            prop.execution_status = "rolled_back"
            pol_row = get_or_create_policy(db, tenant_id)
            bandit = load_bandit(pol_row)
            if prop.bandit_context:
                bandit.update(prop.bandit_arm_index, prop.bandit_context, reward=-0.6)
                pol_row.bandit_state = bandit.to_state_dict()
        else:
            prop.status = "approved" if prop.approved_plan_signature else "auto_executed"
            prop.execution_status = "completed"
            if prop.status == "approved":
                _apply_approved_cancellation(db, tenant_id, prop)
        prop.processing_lease_expires_at = None
    elif in_flight_rejected:
        # Another worker currently holds an active unexpired lease — do NOT overwrite proposal state
        pass
    else:
        prop.status = "execution_failed"
        prop.execution_status = "failed_retryable"
        prop.processing_lease_expires_at = None

    append_decision_trace(
        db=db,
        tenant_id=tenant_id,
        proposal_id=prop.id,
        stage=(
            ("rollback_reconciled" if is_rollback else "execution_reconciled")
            if all_ok
            else ("execution_in_flight_rejected" if in_flight_rejected else "execution_retry_failed")
        ),
        actor_email=actor_email,
        erp_result={"all_ok": all_ok, "in_flight_rejected": in_flight_rejected, "retried_count": len(outbox_items), "writebacks": writebacks},
    )
    db.commit()
    return {
        "proposal_id": prop.id,
        "status": prop.status,
        "execution_status": prop.execution_status,
        "in_flight_rejected": in_flight_rejected,
        "retried_count": len(outbox_items),
        "erp_writebacks": writebacks,
    }


async def recover_stuck_proposals(
    db: Session,
    tenant_id: str,
    actor_email: str = "system",
    connector_override: Optional[BaseERPConnector] = None,
    now_fn: Callable[[], datetime] = _utcnow,
) -> Dict[str, Any]:
    """Sweep and recover any proposals stranded in `processing` or `rolling_back` past their lease expiry."""
    now_utc = now_fn()
    stuck = (
        db.query(DecisionProposalRecord)
        .filter(
            DecisionProposalRecord.tenant_id == tenant_id,
            DecisionProposalRecord.status.in_(["processing", "rolling_back"]),
            or_(
                DecisionProposalRecord.processing_lease_expires_at.is_(None),
                DecisionProposalRecord.processing_lease_expires_at <= now_utc,
            ),
        )
        .order_by(DecisionProposalRecord.id.asc())
        .all()
    )
    recovered: List[Dict[str, Any]] = []
    for prop in stuck:
        res = await retry_proposal_execution(
            db=db,
            tenant_id=tenant_id,
            actor_email=actor_email,
            proposal_id=prop.id,
            connector_override=connector_override,
            now_fn=now_fn,
        )
        recovered.append({"proposal_id": prop.id, "status": res["status"], "execution_status": res["execution_status"]})
    return {"recovered_count": len(recovered), "recovered": recovered}


async def rollback_proposal_execution(
    db: Session,
    tenant_id: str,
    actor_email: str,
    proposal_id: int,
    connector_mode: str = "standalone_csv",
    connector_override: Optional[BaseERPConnector] = None,
    lease_ttl_seconds: int = DEFAULT_PROPOSAL_LEASE_SECONDS,
    now_fn: Callable[[], datetime] = _utcnow,
) -> Dict[str, Any]:
    """Reverse an executed warehouse transfer atomically via the durable outbox."""
    prop = db.query(DecisionProposalRecord).filter_by(id=proposal_id, tenant_id=tenant_id).first()
    if not prop:
        raise HTTPException(status_code=404, detail="Proposal not found.")
    if prop.status == "rolled_back":
        return {"idempotent_replay": True, "proposal_id": prop.id, "status": prop.status}

    writebacks = list(prop.erp_writeback_log or [])
    transfer_wb = next(
        (w for w in writebacks if w.get("operation") in ("create_warehouse_transfer", "warehouse_transfer") and w.get("ok")),
        None,
    )
    if not transfer_wb:
        raise HTTPException(status_code=400, detail="No executed warehouse transfer found on this proposal to roll back.")

    claim_now = now_fn()
    lease_expires = claim_now + timedelta(seconds=max(1, int(lease_ttl_seconds)))
    claimed = (
        db.query(DecisionProposalRecord)
        .filter(
            DecisionProposalRecord.id == proposal_id,
            DecisionProposalRecord.tenant_id == tenant_id,
            or_(
                DecisionProposalRecord.status.notin_(["rolled_back", "rolling_back"]),
                and_(
                    DecisionProposalRecord.status == "rolling_back",
                    or_(
                        DecisionProposalRecord.processing_lease_expires_at.is_(None),
                        DecisionProposalRecord.processing_lease_expires_at <= claim_now,
                    ),
                ),
            ),
        )
        .update(
            {
                "status": "rolling_back",
                "processing_started_at": claim_now,
                "processing_lease_expires_at": lease_expires,
            },
            synchronize_session=False,
        )
    )
    db.commit()
    if claimed == 0:
        prop = db.query(DecisionProposalRecord).filter_by(id=proposal_id, tenant_id=tenant_id).first()
        return {"idempotent_replay": True, "proposal_id": proposal_id, "status": prop.status if prop else "rolling_back"}

    try:
        prop = db.query(DecisionProposalRecord).filter_by(id=proposal_id, tenant_id=tenant_id).first()
        plan = dict(prop.plan_json or {})
        qty = int(plan.get("transfer_qty", 0))
        donor_wh = plan.get("donor_warehouse") or "WH-B"
        target_wh = plan.get("target_warehouse") or "WH-A"

        outbox_rev = enqueue_outbox_action(
            db=db,
            tenant_id=tenant_id,
            proposal_id=prop.id,
            action_type="rollback_transfer",
            connector_mode=connector_mode,
            idempotency_key=f"rollback-{prop.id}",
            payload={
                "sku": prop.sku,
                "source_warehouse": target_wh,
                "dest_warehouse": donor_wh,
                "quantity": qty,
            },
        )
        db.commit()

        all_ok, updated_writebacks = await execute_outbox_for_proposal(
            db, prop, [outbox_rev], connector_override=connector_override
        )
        rev_dict = updated_writebacks[-1] if updated_writebacks else {}

        if all_ok:
            prop.status = "rolled_back"
            prop.execution_status = "rolled_back"
            pol_row = get_or_create_policy(db, tenant_id)
            bandit = load_bandit(pol_row)
            if prop.bandit_context:
                bandit.update(prop.bandit_arm_index, prop.bandit_context, reward=-0.6)
                pol_row.bandit_state = bandit.to_state_dict()
        else:
            prop.status = "execution_failed"
            prop.execution_status = "failed_retryable"
        prop.processing_lease_expires_at = None

        append_decision_trace(
            db=db,
            tenant_id=tenant_id,
            proposal_id=prop.id,
            stage="rollback" if all_ok else "rollback_failed",
            actor_email=actor_email,
            erp_result={"all_ok": all_ok, "reversal_writeback": rev_dict},
        )
        db.commit()
        return {"proposal_id": prop.id, "status": prop.status, "reversal_writeback": rev_dict}
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        stranded = db.query(DecisionProposalRecord).filter_by(id=proposal_id, tenant_id=tenant_id).first()
        if stranded is not None and stranded.status == "rolling_back":
            stranded.status = "execution_failed"
            stranded.execution_status = "failed_retryable"
            stranded.processing_lease_expires_at = None
            append_decision_trace(
                db=db,
                tenant_id=tenant_id,
                proposal_id=proposal_id,
                stage="rollback_error_recovered",
                actor_email=actor_email,
                erp_result={"error": f"{type(exc).__name__}: {exc}"},
            )
            db.commit()
        raise
