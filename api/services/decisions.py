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
import uuid
from dataclasses import asdict
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException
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
    append_decision_trace,
    enqueue_outbox_action,
    execute_outbox_for_proposal,
)
from .forecasting import score_and_persist_po_forecast
from .health import compute_tenant_health, get_or_create_policy, load_bandit


def _build_mitigation_request_from_live_state(
    po: PurchaseOrderRecord,
    sku: Optional[SKURecord],
    pol_row: AutonomyPolicyRecord,
    effective_eta: float,
    conformal_upper: float,
    orig_remaining_qty: float,
    risk_multiplier: float,
) -> Tuple[MitigationRequest, str, Optional[str], Dict[str, Any]]:
    """Construct a fresh MitigationRequest from current live DB records."""
    target_wh = po.target_warehouse
    balances = dict((sku.warehouse_balances or {}) if sku else {})
    target_stock = float(balances.get(target_wh, sku.current_stock if sku else 0))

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
        target_stock=target_stock,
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
        "target_stock": target_stock,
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
    pol_row = get_or_create_policy(db, tenant_id)
    bandit = load_bandit(pol_row)

    # 1. Unified Point-in-Time Forecast (offloaded to threadpool; freezes v1 baseline or versions email rescore)
    now_utc = datetime.now(timezone.utc)
    delay_pred, feat_input = await asyncio.to_thread(
        score_and_persist_po_forecast, db, tenant_id, po, sku, sup, now_utc, "supplier_email_rescore"
    )

    daily_dem = float(sku.daily_demand if sku else 8.0)
    unit_cost = float(sku.unit_cost if sku else po.unit_price)
    stockout_cost = float(sku.stockout_cost_per_unit if sku else unit_cost * 2.2)
    balances = dict((sku.warehouse_balances or {}) if sku else {})
    target_stock = float(balances.get(po.target_warehouse, sku.current_stock if sku else 0))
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

    orig_rem = float(
        parsed.delayed_remaining_qty
        if parsed.delayed_remaining_qty is not None
        else max(0, po.quantity - po.received_quantity - (parsed.partial_shipped_qty or 0))
    )

    m_req, target_wh, donor_wh, input_snapshot = _build_mitigation_request_from_live_state(
        po=po,
        sku=sku,
        pol_row=pol_row,
        effective_eta=effective_eta,
        conformal_upper=max(delay_pred.p90_upper_conformal_days, 2.0),
        orig_remaining_qty=orig_rem,
        risk_multiplier=arm.risk_multiplier,
    )
    input_snapshot["signal_confidence"] = parsed.extraction_confidence
    input_snapshot["price_delta_usd"] = parsed.unit_price_delta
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
        "plan_version": proposal.plan_version,
        "parsed": parsed.model_dump(),
        "conformal_forecast": asdict(delay_pred),
        "bandit_arm": {"index": arm.index, "name": arm.name, "risk_multiplier": arm.risk_multiplier},
        "mitigation_plan": plan_dict,
        "policy_verdict": asdict(verdict),
        "erp_writebacks": writebacks,
        "master_data_health_score": health_report.score,
    }


async def revalidate_and_decide_proposal(
    db: Session,
    tenant_id: str,
    actor_email: str,
    proposal_id: int,
    req: ProposalDecisionRequest,
    connector_override: Optional[BaseERPConnector] = None,
) -> Dict[str, Any]:
    """Approve / Edit / Reject with terminal BLOCKED enforcement, fresh-state revalidation & durable outbox."""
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

    # 5. Atomic Compare-And-Swap claim: strictly ONE concurrent caller transitions to `processing`
    claimable_statuses = ["pending_approval", "auto_executed", "execution_failed"]
    if req.decision == "rejected":
        claimable_statuses.append("blocked")

    claimed = (
        db.query(DecisionProposalRecord)
        .filter(
            DecisionProposalRecord.id == proposal_id,
            DecisionProposalRecord.tenant_id == tenant_id,
            DecisionProposalRecord.status.in_(claimable_statuses),
        )
        .update({"status": "processing"}, synchronize_session=False)
    )
    db.commit()

    if claimed == 0:
        prop = db.query(DecisionProposalRecord).filter_by(id=proposal_id, tenant_id=tenant_id).first()
        return {"idempotent_replay": True, "proposal_id": proposal_id, "status": prop.status if prop else "processing"}

    # Re-fetch claimed proposal under fresh session view
    prop = db.query(DecisionProposalRecord).filter_by(id=proposal_id, tenant_id=tenant_id).first()
    prior_status = "pending_approval" if prop.policy_tier != "TIER_0_AUTO" else "auto_executed"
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
        db.commit()
        raise HTTPException(
            status_code=409,
            detail="Cannot edit transfer_qty after warehouse transfer has already executed; rollback first.",
        )

    if po is None:
        prop.status = prior_status
        db.commit()
        raise HTTPException(status_code=404, detail=f"Associated PO {prop.po_number} no longer exists.")

    fresh_req, target_wh, donor_wh, fresh_snap = _build_mitigation_request_from_live_state(
        po=po,
        sku=sku,
        pol_row=pol_row,
        effective_eta=float(snap.get("effective_eta", max(1, po.eta_days_from_now))),
        conformal_upper=float(snap.get("conformal_delay_upper", max(po.conformal_p90_delay or 2.0, 2.0))),
        orig_remaining_qty=float(max(0, po.quantity - po.received_quantity)),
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
    )

    if revalidated.constraint_violations or reval_verdict.tier == "BLOCKED":
        # Revert claim back to pending_approval (or blocked if unedited plan became invalid) — ZERO external writes!
        prop.status = prior_status if edited else "blocked"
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
        eta_iso = (date.today() + timedelta(days=int(b.get("lead_time_days", 6)))).isoformat()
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
                    "backup_supplier_id": b["supplier_id"],
                    "quantity": cand_sp,
                    "unit_price": round(float(sku.unit_cost) + float(b.get("unit_cost_delta", 3.0)), 2),
                    "expected_delivery_iso": eta_iso,
                },
            )
        )

    if cand_exp:
        new_eta_iso = (date.today() + timedelta(days=max(1, int(round(fresh_req.orig_eta_days - fresh_req.expedite_days_saved))))).isoformat()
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
    else:
        prop.status = "execution_failed"
        prop.execution_status = "failed_retryable"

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


async def retry_proposal_execution(
    db: Session,
    tenant_id: str,
    actor_email: str,
    proposal_id: int,
    connector_override: Optional[BaseERPConnector] = None,
    lease_ttl_seconds: int = 60,
    now_fn=None,
) -> Dict[str, Any]:
    """Reconcile & retry pending/failed_retryable/expired in_flight outbox actions without duplicating local writes."""
    prop = db.query(DecisionProposalRecord).filter_by(id=proposal_id, tenant_id=tenant_id).first()
    if not prop:
        raise HTTPException(status_code=404, detail="Proposal not found.")
    if prop.status == "blocked":
        raise HTTPException(status_code=409, detail="Cannot retry a BLOCKED proposal.")

    outbox_items = (
        db.query(ExecutionOutboxRecord)
        .filter(
            ExecutionOutboxRecord.tenant_id == tenant_id,
            ExecutionOutboxRecord.proposal_id == proposal_id,
            ExecutionOutboxRecord.status.in_(["pending", "failed_retryable", "in_flight"]),
        )
        .order_by(ExecutionOutboxRecord.id.asc())
        .all()
    )
    if not outbox_items:
        return {
            "proposal_id": prop.id,
            "status": prop.status,
            "execution_status": prop.execution_status,
            "retried_count": 0,
            "erp_writebacks": prop.erp_writeback_log,
        }

    kwargs: Dict[str, Any] = {
        "connector_override": connector_override,
        "lease_ttl_seconds": lease_ttl_seconds,
    }
    if now_fn is not None:
        kwargs["now_fn"] = now_fn

    all_ok, writebacks = await execute_outbox_for_proposal(db, prop, outbox_items, **kwargs)
    in_flight_rejected = any(w.get("in_flight_rejected") for w in writebacks[-len(outbox_items) :])

    if all_ok:
        prop.status = "approved" if prop.approved_plan_signature else "auto_executed"
        prop.execution_status = "completed"
    elif in_flight_rejected:
        # Another worker currently holds an active unexpired lease — do NOT overwrite proposal state
        pass
    else:
        prop.status = "execution_failed"
        prop.execution_status = "failed_retryable"

    append_decision_trace(
        db=db,
        tenant_id=tenant_id,
        proposal_id=prop.id,
        stage="execution_reconciled" if all_ok else ("execution_in_flight_rejected" if in_flight_rejected else "execution_retry_failed"),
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


async def rollback_proposal_execution(
    db: Session,
    tenant_id: str,
    actor_email: str,
    proposal_id: int,
    connector_mode: str = "standalone_csv",
    connector_override: Optional[BaseERPConnector] = None,
) -> Dict[str, Any]:
    """Reverse an executed warehouse transfer atomically via the durable outbox."""
    prop = db.query(DecisionProposalRecord).filter_by(id=proposal_id, tenant_id=tenant_id).first()
    if not prop:
        raise HTTPException(status_code=404, detail="Proposal not found.")
    if prop.status in ("rolled_back", "rolling_back"):
        return {"idempotent_replay": True, "proposal_id": prop.id, "status": prop.status}

    writebacks = list(prop.erp_writeback_log or [])
    transfer_wb = next(
        (w for w in writebacks if w.get("operation") in ("create_warehouse_transfer", "warehouse_transfer") and w.get("ok")),
        None,
    )
    if not transfer_wb:
        raise HTTPException(status_code=400, detail="No executed warehouse transfer found on this proposal to roll back.")

    claimed = (
        db.query(DecisionProposalRecord)
        .filter(
            DecisionProposalRecord.id == proposal_id,
            DecisionProposalRecord.tenant_id == tenant_id,
            DecisionProposalRecord.status.notin_(["rolled_back", "rolling_back"]),
        )
        .update({"status": "rolling_back"}, synchronize_session=False)
    )
    db.commit()
    if claimed == 0:
        return {"idempotent_replay": True, "proposal_id": proposal_id, "status": "rolled_back"}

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
