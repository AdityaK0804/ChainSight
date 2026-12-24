import asyncio

import pytest
from fastapi import HTTPException

from api.models import DecisionProposalRecord, PurchaseOrderRecord, SKURecord
from api.schemas import ProposalDecisionRequest
from api.services.decisions import revalidate_and_decide_proposal, retry_proposal_execution
from leadlock.connectors.base import BaseERPConnector, ERPWriteResult
from leadlock.parser import parse_supplier_email_deterministic
from tests.test_audit_regressions import _signup_and_seed, audit_env  # noqa: F401

PO = "PO-2026-0891"
KNOWN = {PO: {"unit_price": 28.5, "expected_delivery": "2027-01-05"}}
REAL = f"Urgent: {PO} is cancelled due to factory fire."


def _mail(client, hdr, text):
    res = client.post("/v1/signals/email", headers=hdr, json={"raw_text": text, "prefer_llm": False})
    assert res.status_code == 200, res.text
    return res.json()


def _status(client, hdr):
    orders = client.get("/v1/orders", headers=hdr).json()["orders"]
    return next(o["status"] for o in orders if o["po_number"] == PO)


def _receive(client, hdr):
    body = {"po_number": PO, "quantity_received": 10, "actual_lead_days": 14}
    return client.post("/v1/receipts/record", headers=hdr, json=body).status_code


def _decide(client, hdr, proposal_id, decision):
    return client.post(f"/v1/proposals/{proposal_id}/decide", headers=hdr, json={"decision": decision})


class _ToggleERPConnector(BaseERPConnector):
    name = "toggle_erp"

    def __init__(self, should_fail: bool = True) -> None:
        self.should_fail = should_fail

    async def fetch_open_pos(self):
        return []

    async def fetch_warehouse_balances(self):
        return []

    async def create_warehouse_transfer(
        self, sku: str, source_warehouse: str, dest_warehouse: str, quantity: int, idempotency_key: str
    ) -> ERPWriteResult:
        if self.should_fail:
            return ERPWriteResult(False, self.name, "create_warehouse_transfer", idempotency_key, None, "mock://fail", {}, "transient ERP outage")
        return ERPWriteResult(True, self.name, "create_warehouse_transfer", idempotency_key, "TR-OK-1", "mock://ok", {})

    async def create_split_purchase_order(
        self, sku: str, backup_supplier_id: str, quantity: int, unit_price: float, expected_delivery_iso: str, idempotency_key: str
    ) -> ERPWriteResult:
        if self.should_fail:
            return ERPWriteResult(False, self.name, "create_split_purchase_order", idempotency_key, None, "mock://fail", {}, "transient ERP outage")
        return ERPWriteResult(True, self.name, "create_split_purchase_order", idempotency_key, "PO-SPLIT-OK-1", "mock://ok", {})

    async def update_purchase_order_eta(
        self, po_number: str, new_expected_delivery_iso: str, notes: str, idempotency_key: str
    ) -> ERPWriteResult:
        if self.should_fail:
            return ERPWriteResult(False, self.name, "update_purchase_order_eta", idempotency_key, None, "mock://fail", {}, "transient ERP outage")
        return ERPWriteResult(True, self.name, "update_purchase_order_eta", idempotency_key, "ETA-OK-1", "mock://ok", {})


@pytest.mark.parametrize(
    "text, expected",
    [
        (f"{PO} ships on time. Our cancellation policy is attached.", "confirmation"),
        (f"We might have to cancel {PO}, not sure yet, will let you know.", "ambiguous"),
        (f"Please do not worry, we will never need to cancel {PO}.", "ambiguous"),
        (f"{PO} is delayed 5 days. Do you want to cancel?", "delay"),
        (f"{PO} delayed 5 days. The other order PO-2026-0777 was cancelled.", "delay"),
        (REAL, "cancellation"),
        (f"We cannot fulfill {PO}; order cancelled.", "cancellation"),
        (f"Unable to supply {PO}, please cancel.", "cancellation"),
    ],
)
def test_parser_only_reports_real_cancellations_of_this_po(text, expected):
    assert parse_supplier_email_deterministic(text, known_open_pos=KNOWN).event_type == expected


def test_cancellation_waits_for_approval_and_reject_leaves_order_live(audit_env):  # noqa: F811
    client, _ = audit_env
    hdr, _ = _signup_and_seed(client)
    before = _status(client, hdr)
    body = _mail(client, hdr, REAL)
    assert body["status"] == "pending_approval"
    assert body["po_status"] == before == _status(client, hdr)
    assert _receive(client, hdr) == 200
    assert _decide(client, hdr, body["proposal_id"], "rejected").status_code == 200
    assert _status(client, hdr) == before
    assert _receive(client, hdr) == 200


def test_approving_cancellation_cancels_order(audit_env):  # noqa: F811
    client, _ = audit_env
    hdr, _ = _signup_and_seed(client)
    body = _mail(client, hdr, REAL)
    res = _decide(client, hdr, body["proposal_id"], "approved")
    assert res.status_code == 200 and res.json()["status"] == "approved", res.text
    assert _status(client, hdr) == "cancelled"
    assert _receive(client, hdr) == 409


def test_cancellation_needs_approval_even_when_no_action_is_planned(audit_env):  # noqa: F811
    client, Session = audit_env
    hdr, tenant_id = _signup_and_seed(client)
    with Session() as db:
        sku = db.query(SKURecord).filter_by(tenant_id=tenant_id, sku="DSP-042").one()
        sku.current_stock = 100000
        sku.warehouse_balances = {k: 100000 for k in sku.warehouse_balances}
        db.commit()
    before = _status(client, hdr)
    body = _mail(client, hdr, REAL)
    plan = body["mitigation_plan"]
    assert (plan["transfer_qty"], plan["split_qty"], plan["expedite"]) == (0, 0, False)
    assert body["status"] == "pending_approval"
    assert _status(client, hdr) == before


def test_cancellation_waits_for_retry_when_erp_write_fails_on_approval(audit_env):  # noqa: F811
    client, Session = audit_env
    hdr, tenant_id = _signup_and_seed(client)
    before = _status(client, hdr)
    body = _mail(client, hdr, REAL)
    prop_id = body["proposal_id"]
    assert body["status"] == "pending_approval"
    assert _status(client, hdr) == before

    connector = _ToggleERPConnector(should_fail=True)
    with Session() as db:
        failed = asyncio.run(
            revalidate_and_decide_proposal(
                db=db,
                tenant_id=tenant_id,
                actor_email="audit@leadlock.io",
                proposal_id=prop_id,
                req=ProposalDecisionRequest(decision="approved"),
                connector_override=connector,
            )
        )
    assert failed["status"] == "execution_failed"
    assert _status(client, hdr) == before
    assert _status(client, hdr) != "cancelled"

    connector.should_fail = False
    with Session() as db:
        retried = asyncio.run(
            retry_proposal_execution(
                db=db,
                tenant_id=tenant_id,
                actor_email="audit@leadlock.io",
                proposal_id=prop_id,
                connector_override=connector,
            )
        )
    assert retried["status"] == "approved"
    assert retried["execution_status"] == "completed"
    assert _status(client, hdr) == "cancelled"
    assert _receive(client, hdr) == 409


@pytest.mark.parametrize(
    "text, expect_cancellation",
    [
        ("PO-2026-0891 is cancelled, let us know if you have questions.", True),
        ("We have cancelled PO-2026-0891, could you confirm receipt?", True),
        ("PO-2026-0891 is on time but PO-2026-0412 is cancelled.", False),
        ("PO-2026-0891 is on time, PO-2026-0412 is cancelled.", False),
        ("Please don\u2019t cancel PO-2026-0891.", False),
        ("If copper does not arrive, PO-2026-0891 will be cancelled.", False),
    ],
)
def test_parser_cancellation_part_scoping_and_apostrophes(text, expect_cancellation):
    known_both = {
        PO: {"unit_price": 28.5, "expected_delivery": "2027-01-05"},
        "PO-2026-0412": {"unit_price": 19.0, "expected_delivery": "2027-01-12"},
    }
    parsed = parse_supplier_email_deterministic(text, known_open_pos=known_both)
    assert parsed.po_number == PO
    assert (parsed.event_type == "cancellation") is expect_cancellation


def test_retry_refused_for_rejected_proposal_after_failed_execution(audit_env):  # noqa: F811
    client, Session = audit_env
    hdr, tenant_id = _signup_and_seed(client)
    before = _status(client, hdr)
    orders_before = len(client.get("/v1/orders", headers=hdr).json()["orders"])

    body = _mail(client, hdr, REAL)
    prop_id = body["proposal_id"]

    connector = _ToggleERPConnector(should_fail=True)
    with Session() as db:
        failed = asyncio.run(
            revalidate_and_decide_proposal(
                db=db,
                tenant_id=tenant_id,
                actor_email="audit@leadlock.io",
                proposal_id=prop_id,
                req=ProposalDecisionRequest(decision="approved"),
                connector_override=connector,
            )
        )
    assert failed["status"] == "execution_failed"
    assert _status(client, hdr) == before

    rej = _decide(client, hdr, prop_id, "rejected")
    assert rej.status_code == 200, rej.text
    assert rej.json()["status"] == "rejected"

    connector.should_fail = False
    with Session() as db:
        with pytest.raises(HTTPException) as exc_info:
            asyncio.run(
                retry_proposal_execution(
                    db=db,
                    tenant_id=tenant_id,
                    actor_email="audit@leadlock.io",
                    proposal_id=prop_id,
                    connector_override=connector,
                )
            )
        assert exc_info.value.status_code == 409

    http_retry = client.post(f"/v1/proposals/{prop_id}/retry-execution", headers=hdr)
    assert http_retry.status_code == 409

    with Session() as db:
        prop = db.query(DecisionProposalRecord).filter_by(tenant_id=tenant_id, id=prop_id).one()
        assert prop.status == "rejected"
        backups = db.query(PurchaseOrderRecord).filter_by(tenant_id=tenant_id, parent_po_number=PO).all()
        assert backups == []

    assert len(client.get("/v1/orders", headers=hdr).json()["orders"]) == orders_before
    assert _status(client, hdr) == before

