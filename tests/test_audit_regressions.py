"""Comprehensive regression tests covering every Critical, High, and Medium audit finding."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from api.database import create_db_engine, get_db, init_db
from api.main import app
from api.models import DecisionProposalRecord, PurchaseOrderRecord, SKURecord
from api.schemas import ProposalDecisionRequest
from api.services.decisions import (
    recover_stuck_proposals,
    retry_proposal_execution,
    revalidate_and_decide_proposal,
    rollback_proposal_execution,
)
from leadlock.connectors.base import BaseERPConnector, ERPWriteResult
from leadlock.connectors.zoho import ZohoInventoryConnector, ZohoSandboxMockTransport
from leadlock.parser import parse_supplier_email_deterministic


@pytest.fixture()
def audit_env(tmp_path):
    engine = create_db_engine(f"sqlite:///{tmp_path}/audit_reg.db")
    init_db(engine)
    Session = sessionmaker(autocommit=False, autoflush=False, bind=engine, future=True)

    def _override():
        db = Session()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override
    try:
        with TestClient(app) as client:
            yield client, Session
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def _signup_and_seed(client: TestClient, email: str = "audit@leadlock.io") -> tuple[dict, str]:
    su = client.post(
        "/v1/auth/signup",
        json={
            "email": email,
            "password": "strongpassword123",
            "full_name": "Audit Owner",
            "workspace_name": "Audit Ops",
        },
    )
    assert su.status_code == 201, su.text
    data = su.json()
    hdr = {"Authorization": f"Bearer {data['access_token']}"}
    assert client.post("/v1/demo/seed", headers=hdr).status_code == 200
    return hdr, data["user"]["tenant_id"]


# ── Critical #1 & #2: Receiving goods adds stock & concurrent receipts are not lost ──


def test_critical_1_receiving_goods_adds_sku_and_warehouse_stock(audit_env):
    client, _ = audit_env
    hdr, _ = _signup_and_seed(client)

    rec = client.post(
        "/v1/receipts/record",
        headers=hdr,
        json={
            "po_number": "PO-2026-0891",
            "quantity_received": 100,
            "actual_lead_days": 14.0,
            "receipt_idempotency_key": "crit1-full-100",
        },
    )
    assert rec.status_code == 200, rec.text
    body = rec.json()
    assert body["po_status"] == "delivered"
    assert body["received_quantity"] == 100
    assert body["current_stock"] == 210
    assert body["warehouse_balances"]["WH-A-Chennai"] == 145
    assert body["warehouse_balances"]["WH-B-Pune"] == 65

    skus = client.get("/v1/skus", headers=hdr).json()["skus"]
    dsp = next(s for s in skus if s["sku"] == "DSP-042")
    assert dsp["current_stock"] == 210
    assert dsp["warehouse_balances"]["WH-A-Chennai"] == 145


def test_critical_2_concurrent_receipts_preserve_all_20_updates(audit_env):
    client, _ = audit_env
    hdr, _ = _signup_and_seed(client)

    def _send_one(i: int):
        return client.post(
            "/v1/receipts/record",
            headers=hdr,
            json={
                "po_number": "PO-2026-0891",
                "quantity_received": 5,
                "actual_lead_days": 15.0,
                "receipt_idempotency_key": f"concurrent-rcpt-{i:02d}",
            },
        )

    with ThreadPoolExecutor(max_workers=10) as pool:
        responses = list(pool.map(_send_one, range(20)))

    assert all(r.status_code == 200 for r in responses), [r.text for r in responses if r.status_code != 200]
    orders = client.get("/v1/orders", headers=hdr).json()["orders"]
    po = next(o for o in orders if o["po_number"] == "PO-2026-0891")
    assert po["received_quantity"] == 100
    assert po["status"] == "delivered"

    skus = client.get("/v1/skus", headers=hdr).json()["skus"]
    dsp = next(s for s in skus if s["sku"] == "DSP-042")
    assert dsp["current_stock"] == 210
    assert dsp["warehouse_balances"]["WH-A-Chennai"] == 145


# ── Critical #3: Public hardcoded webhook signing secret removed & blocked ──


def test_critical_3_public_default_webhook_secret_rejected_and_local_only_blocks_inbound(audit_env, monkeypatch):
    client, _ = audit_env
    hdr, tid = _signup_and_seed(client)

    # Loading connector config must NOT install a public default secret
    cfg = client.get("/v1/connectors/config", headers=hdr).json()
    assert cfg["has_webhook_signing_secret"] is False

    payload = json.dumps(
        {"event_type": "stock_adjustment", "data": {"sku": "DSP-042", "warehouse": "WH-A-Chennai", "quantity": 99999}}
    ).encode("utf-8")
    forged_sig = hmac.new(b"leadlock-webhook-secret", payload, hashlib.sha256).hexdigest()

    attack = client.post(
        f"/v1/webhooks/erp/{tid}/standalone_csv",
        content=payload,
        headers={"Content-Type": "application/json", "X-Leadlock-Signature": forged_sig},
    )
    assert attack.status_code in (401, 403, 404)

    # Setting the deprecated public default secret explicitly must be rejected
    bad_put = client.put(
        "/v1/connectors/config",
        headers=hdr,
        json={"connector_type": "generic_webhook", "webhook_signing_secret": "leadlock-webhook-secret"},
    )
    assert bad_put.status_code == 422

    # Rotate generates a strong unique secret that authenticates properly
    rot = client.post("/v1/connectors/webhook-secret/rotate", headers=hdr)
    assert rot.status_code == 200, rot.text
    real_secret = rot.json()["webhook_signing_secret"]
    assert real_secret.startswith("whsec_") and len(real_secret) >= 32

    good_sig = hmac.new(real_secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()

    # LEADLOCK_LOCAL_ACTIONS_ONLY=1 must ALSO block inbound ERP webhooks
    monkeypatch.setenv("LEADLOCK_LOCAL_ACTIONS_ONLY", "1")
    blocked = client.post(
        f"/v1/webhooks/erp/{tid}/standalone_csv",
        content=payload,
        headers={"Content-Type": "application/json", "X-Leadlock-Signature": good_sig},
    )
    assert blocked.status_code == 403
    monkeypatch.delenv("LEADLOCK_LOCAL_ACTIONS_ONLY", raising=False)

    # Stock remained untouched at 110
    skus = client.get("/v1/skus", headers=hdr).json()["skus"]
    dsp = next(s for s in skus if s["sku"] == "DSP-042")
    assert dsp["current_stock"] == 110


# ── High #4: Cancelled and delivered orders handled accurately ──


def test_high_4_cancelled_order_plans_full_replacement_and_delivered_is_ignored(audit_env):
    client, _ = audit_env
    hdr, _ = _signup_and_seed(client)

    cancel_res = client.post(
        "/v1/signals/email",
        headers=hdr,
        json={"raw_text": "Urgent: PO-2026-0891 is cancelled due to factory fire.", "prefer_llm": False},
    )
    assert cancel_res.status_code == 200, cancel_res.text
    c_body = cancel_res.json()
    assert c_body["parsed"]["event_type"] == "cancellation"
    assert c_body["status"] == "pending_approval"
    assert c_body["po_status"] != "cancelled"
    assert c_body["mitigation_plan"]["expedite"] is False
    assert c_body["mitigation_plan"]["split_qty"] >= 100

    approve_res = client.post(
        f"/v1/proposals/{c_body['proposal_id']}/decide",
        headers=hdr,
        json={"decision": "approved"},
    )
    assert approve_res.status_code == 200, approve_res.text
    assert approve_res.json()["status"] == "approved"

    # Follow-up delay email on the already-cancelled PO creates NO new proposal
    after_cancel = client.post(
        "/v1/signals/email",
        headers=hdr,
        json={"raw_text": "PO-2026-0891 delayed 14 days at port.", "prefer_llm": False},
    )
    assert after_cancel.status_code == 200
    assert after_cancel.json()["proposal_id"] is None
    assert after_cancel.json()["status"] == "ignored_po_cancelled"

    # Fresh workspace: deliver PO first, then send delay email -> ignored!
    hdr2, _ = _signup_and_seed(client, email="delivered@leadlock.io")
    assert (
        client.post(
            "/v1/receipts/record",
            headers=hdr2,
            json={"po_number": "PO-2026-0891", "quantity_received": 100, "actual_lead_days": 14.0},
        ).status_code
        == 200
    )
    after_deliv = client.post(
        "/v1/signals/email",
        headers=hdr2,
        json={"raw_text": "PO-2026-0891 delayed 14 days at port.", "prefer_llm": False},
    )
    assert after_deliv.status_code == 200
    assert after_deliv.json()["proposal_id"] is None
    assert after_deliv.json()["status"] == "ignored_po_delivered"


# ── High #5: Repeat emails create linked backup PO and prevent duplicate purchases ──


def test_high_5_repeat_delay_emails_do_not_duplicate_backup_purchases(audit_env):
    client, _ = audit_env
    hdr, _ = _signup_and_seed(client)

    email_txt = "PO-2026-0891 delayed 14 days at Shenzhen port."
    e1 = client.post("/v1/signals/email", headers=hdr, json={"raw_text": email_txt, "prefer_llm": False})
    assert e1.status_code == 200, e1.text
    p1_id = e1.json()["proposal_id"]
    p1_split = e1.json()["mitigation_plan"]["split_qty"]
    assert p1_split >= 100

    # Send a second copy BEFORE approving #1 to test batch-approval protection too
    e_batch = client.post("/v1/signals/email", headers=hdr, json={"raw_text": email_txt, "prefer_llm": False})
    assert e_batch.status_code == 200
    p_batch_id = e_batch.json()["proposal_id"]
    assert e_batch.json()["existing_open_proposals"]

    # Approve proposal #1 -> creates a real linked backup PO in LeadLock
    app1 = client.post(f"/v1/proposals/{p1_id}/decide", headers=hdr, json={"decision": "approved"})
    assert app1.status_code == 200, app1.text
    assert app1.json()["status"] == "approved"

    orders = client.get("/v1/orders", headers=hdr).json()["orders"]
    backup_pos = [o for o in orders if o.get("parent_po_number") == "PO-2026-0891"]
    assert len(backup_pos) == 1
    assert backup_pos[0]["quantity"] == p1_split

    # Approving the earlier stacked duplicate proposal is blocked (409)
    app_dup = client.post(f"/v1/proposals/{p_batch_id}/decide", headers=hdr, json={"decision": "approved"})
    assert app_dup.status_code == 409

    # Sending the same delay email a third time sees the active backup PO and proposes 0 split units
    e3 = client.post("/v1/signals/email", headers=hdr, json={"raw_text": email_txt, "prefer_llm": False})
    assert e3.status_code == 200
    assert e3.json()["existing_mitigation_orders"]
    assert e3.json()["warnings"]
    assert e3.json()["mitigation_plan"]["split_qty"] == 0


# ── High #6: Stuck processing proposals recover cleanly ──


def test_high_6_stuck_processing_proposal_recovers_after_crash_and_lease_expiry(audit_env):
    client, Session = audit_env
    hdr, tid = _signup_and_seed(client)

    sig = client.post(
        "/v1/signals/email",
        headers=hdr,
        json={"raw_text": "PO-2026-0891 delayed 14 days at port.", "prefer_llm": False},
    )
    prop_id = sig.json()["proposal_id"]

    # Simulate a hard server crash mid-approval leaving the proposal stranded in `processing` with expired lease
    db = Session()
    try:
        prop = db.query(DecisionProposalRecord).filter_by(id=prop_id, tenant_id=tid).first()
        prop.status = "processing"
        prop.processing_started_at = datetime.now(timezone.utc) - timedelta(minutes=10)
        prop.processing_lease_expires_at = datetime.now(timezone.utc) - timedelta(minutes=5)
        db.commit()
    finally:
        db.close()

    # Recovery endpoint clears the expired processing state back to pending_approval
    rec = client.post("/v1/proposals/recover-stuck", headers=hdr)
    assert rec.status_code == 200, rec.text
    assert rec.json()["recovered_count"] == 1
    assert rec.json()["recovered"][0]["status"] == "pending_approval"

    # Now approving succeeds cleanly!
    dec = client.post(f"/v1/proposals/{prop_id}/decide", headers=hdr, json={"decision": "approved"})
    assert dec.status_code == 200, dec.text
    assert dec.json()["status"] == "approved"


# ── High #7: Zoho connector sends Zoho IDs and refreshes expired OAuth tokens ──


def test_high_7_zoho_connector_uses_ids_and_refreshes_oauth_token():
    transport = ZohoSandboxMockTransport(tenant_id="ws-zoho-test")
    # Force initial token to be rejected as expired on the transport
    transport.require_refreshed_token = "expired-other-token"
    persisted: List[tuple[str, datetime]] = []

    zoho = ZohoInventoryConnector(
        organization_id="ORG-1",
        access_token="stale-access-token",
        transport=transport,
        tenant_id="ws-zoho-test",
        refresh_token="zoho-refresh-xyz",
        client_id="client-123",
        client_secret="secret-456",
        token_expires_at=datetime.now(timezone.utc) - timedelta(minutes=5),
        on_token_refreshed=lambda tok, exp: persisted.append((tok, exp)),
    )

    res = asyncio.run(
        zoho.create_warehouse_transfer(
            sku="DSP-042",
            source_warehouse="WH-B-Pune",
            dest_warehouse="WH-A-Chennai",
            quantity=15,
            idempotency_key="tr-id-test",
        )
    )
    assert res.ok is True
    assert transport.refresh_count == 1
    assert len(persisted) == 1
    assert res.payload["from_warehouse_id"] == "zoho-wh-pune"
    assert res.payload["to_warehouse_id"] == "zoho-wh-chennai"
    assert res.payload["line_items"][0]["item_id"] == "zoho-item-dsp-042"

    # Live connector (transport=None) fails fast if Zoho IDs are missing
    live_unmapped = ZohoInventoryConnector(
        organization_id="ORG-LIVE",
        access_token="tok",
        transport=None,
        tenant_id="ws-live",
    )
    live_unmapped._catalog_hydrated = True
    fail_res = asyncio.run(
        live_unmapped.create_warehouse_transfer("DSP-042", "WH-B-Pune", "WH-A-Chennai", 10, "live-k1")
    )
    assert fail_res.ok is False
    assert "requires Zoho IDs" in (fail_res.error or "")


# ── High #8: Order arrival dates count down dynamically ──


def test_high_8_order_eta_counts_down_over_time(audit_env):
    client, Session = audit_env
    hdr, tid = _signup_and_seed(client)

    db = Session()
    try:
        po = db.query(PurchaseOrderRecord).filter_by(tenant_id=tid, po_number="PO-2026-0891").first()
        # Simulate 3 days having passed since the order was entered as 5 days away
        po.expected_arrival_at = datetime.now(timezone.utc) + timedelta(days=2)
        db.commit()
    finally:
        db.close()

    orders = client.get("/v1/orders", headers=hdr).json()["orders"]
    po_out = next(o for o in orders if o["po_number"] == "PO-2026-0891")
    assert po_out["eta_days_from_now"] == 2
    assert po_out["expected_arrival_at"] is not None


# ── Medium: CSV dual stock, NaN/webhook 422, rollback retry status, parser stress, auth hardening ──


def test_medium_csv_reconciles_warehouses_and_rejects_nan(audit_env):
    client, _ = audit_env
    hdr, _ = _signup_and_seed(client)

    # Importing stock of 5 for DSP-042 (originally 45 + 65 = 110) must reconcile warehouses to sum to 5
    csv_ok = "sku,name,current_stock,unit_cost,daily_demand,reorder_point\nDSP-042,OLED Display,5,28.5,9,80\n"
    res = client.post("/v1/connectors/sync/csv", headers=hdr, json={"csv_text": csv_ok})
    assert res.status_code == 200, res.text

    skus = client.get("/v1/skus", headers=hdr).json()["skus"]
    dsp = next(s for s in skus if s["sku"] == "DSP-042")
    assert dsp["current_stock"] == 5
    assert sum(dsp["warehouse_balances"].values()) == 5

    # NaN unit_cost must return 422, never 500
    csv_nan = "sku,name,current_stock,unit_cost,daily_demand,reorder_point\nDSP-042,OLED Display,5,nan,9,80\n"
    bad = client.post("/v1/connectors/sync/csv", headers=hdr, json={"csv_text": csv_nan})
    assert bad.status_code == 422


def test_medium_webhook_non_numeric_quantity_returns_422_not_500(audit_env):
    client, _ = audit_env
    hdr, tid = _signup_and_seed(client)
    secret = client.post("/v1/connectors/webhook-secret/rotate", headers=hdr).json()["webhook_signing_secret"]

    raw = json.dumps(
        {"event_type": "stock_adjustment", "data": {"sku": "DSP-042", "warehouse": "WH-A-Chennai", "quantity": "not-a-number"}}
    ).encode("utf-8")
    sig = hmac.new(secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()
    res = client.post(
        f"/v1/webhooks/erp/{tid}/standalone_csv",
        content=raw,
        headers={"Content-Type": "application/json", "X-Leadlock-Signature": sig},
    )
    assert res.status_code == 422


class _FlakyRollbackConnector(BaseERPConnector):
    name = "flaky_rollback"

    def __init__(self) -> None:
        self.calls = 0

    async def fetch_open_pos(self) -> List[Dict[str, Any]]:
        return []

    async def fetch_warehouse_balances(self) -> List[Dict[str, Any]]:
        return []

    async def create_warehouse_transfer(
        self, sku: str, source_warehouse: str, dest_warehouse: str, quantity: int, idempotency_key: str
    ) -> ERPWriteResult:
        self.calls += 1
        if self.calls == 1:
            return ERPWriteResult(False, self.name, "create_warehouse_transfer", idempotency_key, None, "mock://fail", {}, "transient timeout")
        return ERPWriteResult(True, self.name, "create_warehouse_transfer", idempotency_key, "REV-OK-1", "mock://ok", {})

    async def create_split_purchase_order(self, *args, **kwargs) -> ERPWriteResult:
        return ERPWriteResult(True, self.name, "create_split_purchase_order", "k", "PO-OK", "mock://ok", {})

    async def update_purchase_order_eta(self, *args, **kwargs) -> ERPWriteResult:
        return ERPWriteResult(True, self.name, "update_purchase_order_eta", "k", "ETA-OK", "mock://ok", {})


def test_medium_rollback_retry_sets_rolled_back_status_not_approved(audit_env):
    client, Session = audit_env
    hdr, tid = _signup_and_seed(client)

    sig = client.post(
        "/v1/signals/email",
        headers=hdr,
        json={"raw_text": "PO-2026-0891 delayed 12 days at port.", "prefer_llm": False},
    )
    prop_id = sig.json()["proposal_id"]
    dec = client.post(
        f"/v1/proposals/{prop_id}/decide",
        headers=hdr,
        json={"decision": "approved", "edited_transfer_qty": 10, "edited_split_qty": 0, "edited_expedite": False},
    )
    assert dec.status_code == 200, dec.text

    flaky = _FlakyRollbackConnector()
    db = Session()
    try:
        rb1 = asyncio.run(
            rollback_proposal_execution(db, tid, "audit@leadlock.io", prop_id, connector_override=flaky)
        )
        assert rb1["status"] == "execution_failed"

        rb2 = asyncio.run(
            retry_proposal_execution(db, tid, "audit@leadlock.io", prop_id, connector_override=flaky)
        )
        assert rb2["status"] == "rolled_back"
        assert rb2["execution_status"] == "rolled_back"

        sku = db.query(SKURecord).filter_by(tenant_id=tid, sku="DSP-042").first()
        assert sku.warehouse_balances["WH-B-Pune"] == 65
        assert sku.warehouse_balances["WH-A-Chennai"] == 45
    finally:
        db.close()


def test_medium_parser_negation_word_numbers_ranges_and_dmy_dates():
    known = {"PO-2026-0891": {"unit_price": 28.50, "expected_delivery": "2027-01-05"}}

    neg = parse_supplier_email_deterministic(
        "Good news: PO-2026-0891 is not delayed 14 days and remains on track.",
        known_open_pos=known,
        reference_date=date(2027, 1, 1),
    )
    assert neg.eta_slip_days == 0
    assert neg.event_type == "confirmation"

    words = parse_supplier_email_deterministic(
        "Update on PO-2026-0891: shipment is two weeks late due to port congestion.",
        known_open_pos=known,
        reference_date=date(2027, 1, 1),
    )
    assert words.eta_slip_days == 14
    assert words.event_type == "delay"

    rng = parse_supplier_email_deterministic(
        "PO-2026-0891 is delayed 3-5 days because of customs inspection.",
        known_open_pos=known,
        reference_date=date(2027, 1, 1),
    )
    assert rng.eta_slip_days == 5
    assert rng.event_type == "delay"

    dmy = parse_supplier_email_deterministic(
        "PO-2026-0891 delivery moved to 19/01/2027.",
        known_open_pos=known,
        reference_date=date(2027, 1, 1),
    )
    assert dmy.revised_eta_date == "2027-01-19"
    assert dmy.eta_slip_days == 14
    assert dmy.event_type == "delay"


def test_medium_auth_email_validation_login_rate_limit_and_member_removal(audit_env):
    client, _ = audit_env

    # Invalid email rejected with 422
    bad_su = client.post(
        "/v1/auth/signup",
        json={"email": "notanemail", "password": "strongpassword123", "full_name": "Bad", "workspace_name": "Bad"},
    )
    assert bad_su.status_code == 422

    hdr, _ = _signup_and_seed(client, email="ratelimit@leadlock.io")

    # Add and remove a member
    mem = client.post(
        "/v1/auth/members",
        headers=hdr,
        json={"email": "tempbuyer@leadlock.io", "password": "buyerpassword123", "full_name": "Temp Buyer", "role": "buyer"},
    )
    assert mem.status_code == 201
    mem_id = mem.json()["id"]
    mem_tok = client.post(
        "/v1/auth/login",
        json={"email": "tempbuyer@leadlock.io", "password": "buyerpassword123"},
    ).json()["access_token"]

    rem = client.delete(f"/v1/auth/members/{mem_id}", headers=hdr)
    assert rem.status_code == 200
    assert rem.json()["removed"] is True

    # Removed member's token and login are immediately rejected
    assert client.get("/v1/auth/me", headers={"Authorization": f"Bearer {mem_tok}"}).status_code == 401
    assert (
        client.post(
            "/v1/auth/login",
            json={"email": "tempbuyer@leadlock.io", "password": "buyerpassword123"},
        ).status_code
        == 401
    )

    # Brute-force wrong passwords trigger HTTP 429 after 5 failed attempts
    statuses = []
    for _ in range(7):
        r = client.post("/v1/auth/login", json={"email": "ratelimit@leadlock.io", "password": "wrongpassword"})
        statuses.append(r.status_code)
    assert statuses[:5] == [401, 401, 401, 401, 401]
    assert 429 in statuses[5:]
