"""Signals ingestion, decision proposals, approval/retry/rollback, immutable trace, and receipt feedback router."""

from __future__ import annotations

import base64

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from leadlock.parser import extract_text_from_attachment

from ..auth import AuthContext, require_roles
from ..database import get_db
from ..models import DecisionProposalRecord, DecisionTraceRecord, InboundSignalRecord
from ..schemas import (
    ConnectorMode,
    EmailIngestRequest,
    EmailWithAttachmentRequest,
    ProposalDecisionRequest,
    ReceiptRecordRequest,
)
from ..services.decisions import (
    ingest_email_and_propose,
    recover_stuck_proposals,
    retry_proposal_execution,
    revalidate_and_decide_proposal,
    rollback_proposal_execution,
)
from ..services.feedback import record_receipt_and_close_feedback

router = APIRouter()


@router.get("/v1/signals", tags=["Signals & Decisions"])
def list_signals(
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


@router.post("/v1/signals/email", tags=["Signals & Decisions"])
async def ingest_supplier_email(
    req: EmailIngestRequest,
    auth: AuthContext = Depends(require_roles("owner", "buyer")),
    db: Session = Depends(get_db),
):
    return await ingest_email_and_propose(
        db=db,
        tenant_id=auth.tenant_id,
        actor_email=auth.email,
        req=req,
    )


@router.post("/v1/signals/email-attachment", tags=["Signals & Decisions"])
async def ingest_email_with_attachment(
    req: EmailWithAttachmentRequest,
    auth: AuthContext = Depends(require_roles("owner", "buyer")),
    db: Session = Depends(get_db),
):
    try:
        raw_bytes = base64.b64decode(req.attachment_base64)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid base64 attachment.")

    extracted = extract_text_from_attachment(req.attachment_filename, raw_bytes)
    combined = f"{req.email_body.strip()}\n\n[Attachment: {req.attachment_filename}]\n{extracted}".strip()
    if len(combined) < 5:
        raise HTTPException(status_code=400, detail="No readable text found in email body or attachment.")

    res = await ingest_email_and_propose(
        db=db,
        tenant_id=auth.tenant_id,
        actor_email=auth.email,
        req=EmailIngestRequest(
            sender_email=req.sender_email,
            raw_text=combined,
            idempotency_key=req.idempotency_key,
            connector=req.connector,
            prefer_llm=req.prefer_llm,
        ),
    )
    res["attachment_filename"] = req.attachment_filename
    res["attachment_chars_extracted"] = len(extracted)
    return res


@router.get("/v1/proposals", tags=["Signals & Decisions"])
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
                "execution_status": r.execution_status,
                "plan_version": r.plan_version,
                "critic_verdict": r.critic_verdict,
                "policy_tier": r.policy_tier,
                "policy_reasons": r.policy_reasons,
                "action_permissions": r.action_permissions,
                "approval_signature": r.approval_signature,
                "bandit_arm": r.bandit_arm_name,
                "expected_savings_usd": r.expected_savings_usd,
                "plan": r.plan_json,
                "critic_trace": r.critic_trace,
                "erp_writebacks": r.erp_writeback_log,
            }
            for r in rows
        ],
    }


@router.get("/v1/proposals/{proposal_id}/trace", tags=["Signals & Decisions"])
def get_proposal_decision_trace(
    proposal_id: int,
    auth: AuthContext = Depends(require_roles("owner", "buyer", "viewer")),
    db: Session = Depends(get_db),
):
    """Return the immutable append-only decision provenance trail for a proposal."""
    prop = db.query(DecisionProposalRecord).filter_by(id=proposal_id, tenant_id=auth.tenant_id).first()
    if not prop:
        raise HTTPException(status_code=404, detail="Proposal not found.")
    traces = (
        db.query(DecisionTraceRecord)
        .filter_by(tenant_id=auth.tenant_id, proposal_id=proposal_id)
        .order_by(DecisionTraceRecord.id.asc())
        .all()
    )
    return {
        "proposal_id": prop.id,
        "status": prop.status,
        "plan_version": prop.plan_version,
        "count": len(traces),
        "traces": [
            {
                "id": t.id,
                "stage": t.stage,
                "actor_email": t.actor_email,
                "model_version": t.model_version,
                "feature_schema_version": t.feature_schema_version,
                "input_snapshot": t.input_snapshot_json,
                "constraints_snapshot": t.constraints_snapshot_json,
                "proposal_snapshot": t.proposal_snapshot_json,
                "approval_snapshot": t.approval_snapshot_json,
                "erp_result": t.erp_result_json,
                "created_at": t.created_at.isoformat(),
            }
            for t in traces
        ],
    }


@router.post("/v1/proposals/{proposal_id}/decide", tags=["Signals & Decisions"])
async def decide_proposal(
    proposal_id: int,
    req: ProposalDecisionRequest,
    auth: AuthContext = Depends(require_roles("owner", "buyer")),
    db: Session = Depends(get_db),
):
    return await revalidate_and_decide_proposal(
        db=db,
        tenant_id=auth.tenant_id,
        actor_email=auth.email,
        proposal_id=proposal_id,
        req=req,
    )


@router.post("/v1/proposals/{proposal_id}/retry-execution", tags=["Signals & Decisions"])
async def retry_execution(
    proposal_id: int,
    auth: AuthContext = Depends(require_roles("owner", "buyer")),
    db: Session = Depends(get_db),
):
    return await retry_proposal_execution(
        db=db,
        tenant_id=auth.tenant_id,
        actor_email=auth.email,
        proposal_id=proposal_id,
    )


@router.post("/v1/proposals/{proposal_id}/rollback", tags=["Signals & Decisions"])
async def rollback_proposal(
    proposal_id: int,
    connector_mode: ConnectorMode = Query(default="standalone_csv"),
    auth: AuthContext = Depends(require_roles("owner", "buyer")),
    db: Session = Depends(get_db),
):
    return await rollback_proposal_execution(
        db=db,
        tenant_id=auth.tenant_id,
        actor_email=auth.email,
        proposal_id=proposal_id,
        connector_mode=connector_mode,
    )


@router.post("/v1/proposals/recover-stuck", tags=["Signals & Decisions"])
async def recover_stuck(
    auth: AuthContext = Depends(require_roles("owner", "buyer")),
    db: Session = Depends(get_db),
):
    return await recover_stuck_proposals(
        db=db,
        tenant_id=auth.tenant_id,
        actor_email=auth.email,
    )


@router.post("/v1/receipts/record", tags=["Closed-Loop Feedback"])
def record_receipt(
    req: ReceiptRecordRequest,
    auth: AuthContext = Depends(require_roles("owner", "buyer")),
    db: Session = Depends(get_db),
):
    return record_receipt_and_close_feedback(
        db=db,
        tenant_id=auth.tenant_id,
        po_number=req.po_number,
        quantity_received=req.quantity_received,
        actual_lead_days=req.actual_lead_days,
        realized_stockout_cost_usd=req.realized_stockout_cost_usd,
        receipt_idempotency_key=req.receipt_idempotency_key,
        received_at=req.received_at,
        is_final_receipt=req.is_final_receipt,
        actor_email=auth.email,
    )
