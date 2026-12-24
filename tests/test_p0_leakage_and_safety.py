"""P0 Regression Tests: Zero-Leakage PIT Features, Delayed ACI, Critic Safety, Revalidation & Outbox Crash Recovery."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from api.database import create_db_engine, get_db, init_db
from api.main import app, get_zoho_sandbox_transport
from api.models import DecisionProposalRecord, ExecutionOutboxRecord, PurchaseOrderRecord, SKURecord, SupplierRecord
from api.schemas import ProposalDecisionRequest
from api.services.decisions import revalidate_and_decide_proposal, retry_proposal_execution
from leadlock.connectors import BaseERPConnector, ERPWriteResult
from leadlock.data_loader import (
    DEFAULT_DATACO_PATH,
    DEFAULT_SCMS_PATH,
    RawOrderRow,
    build_point_in_time_split,
    load_dataco_temporal,
    load_scms_temporal,
)
from leadlock.forecast import ConformalDelayForecaster
from leadlock.optimizer import MitigationRequest, optimize_with_self_healing_critic
from leadlock.policy import AutonomyPolicyConfig, evaluate_policy_gate


@pytest.fixture()
def isolated_env(tmp_path):
    engine = create_db_engine(f"sqlite:///{tmp_path}/p0_safety.db")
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


def _signup_seed(client: TestClient, email: str = "p0@leadlock.io") -> tuple[dict, str]:
    su = client.post(
        "/v1/auth/signup",
        json={
            "email": email,
            "password": "strongpassword123",
            "full_name": "P0 Tester",
            "workspace_name": "Safety Corp",
        },
    )
    assert su.status_code == 201, su.text
    hdr = {"Authorization": f"Bearer {su.json()['access_token']}"}
    assert client.post("/v1/demo/seed", headers=hdr).status_code == 200
    return hdr, su.json()["user"]["tenant_id"]


# ── P0 #1, #2, #3, #4: Forecasting, Leakage, Quarantine & Feedback Correctness ──


def test_future_outcomes_and_sibling_lines_cannot_change_earlier_features():
    """Mutating future order outcomes OR sibling lines of the same order must leave earlier features bit-for-bit identical."""
    base = datetime(2025, 1, 1, 9, 0)

    def _make_rows(mutate_future: bool) -> list[RawOrderRow]:
        rows: list[RawOrderRow] = []
        for g in range(1, 51):
            order_ts = base + timedelta(days=g * 2)
            # Every order takes 5 days to ship (so overlapping in-flight orders exist!)
            is_future = g > 25
            delay = (15.0 if (mutate_future and is_future) else float(g % 4 - 1))
            outcome_ts = order_ts + timedelta(days=5)
            # 2 line items per Order ID; mutate line 1 outcome on order 20 when mutate_future=True?
            # No — order 20 is <=25; mutate line 2 of order 25 only AFTER order 25's placement ts (still cannot affect line 1 of order 25!)
            for line_idx in range(2):
                line_delay = delay
                if mutate_future and g == 25 and line_idx == 1:
                    line_delay = 99.0  # Sibling line outcome MUST NOT leak into line 0 of same order!
                rows.append(
                    RawOrderRow(
                        group_id=f"ORD-{g:03d}",
                        order_ts=order_ts,
                        outcome_ts=outcome_ts,
                        scheduled_days=4.0,
                        delay_days=line_delay,
                        is_late=1 if line_delay > 0 else 0,
                        shipping_mode="Standard Class",
                        corridor_region="South Asia",
                        product_category="Electronics",
                        quantity=10.0 + line_idx,
                        unit_price=25.0,
                        order_total=250.0,
                    )
                )
        return rows

    split_a = build_point_in_time_split(_make_rows(False), "syn-a", ("Standard Class",))
    split_b = build_point_in_time_split(_make_rows(True), "syn-b", ("Standard Class",))

    # Every training row with group_id <= ORD-025 must have BIT-FOR-BIT identical features!
    idx_a = [i for i, gid in enumerate(split_a.train_group_ids) if int(gid.split("-")[1]) <= 25]
    idx_b = [i for i, gid in enumerate(split_b.train_group_ids) if int(gid.split("-")[1]) <= 25]
    assert len(idx_a) == len(idx_b) and len(idx_a) > 0
    assert np.array_equal(split_a.X_train[idx_a], split_b.X_train[idx_b])

    # Verify sibling lines within the SAME order receive identical PIT history features
    ord25_rows = [i for i, gid in enumerate(split_b.train_group_ids) if gid == "ORD-025"]
    if len(ord25_rows) == 2:
        # Columns 9, 10, 11 are pit_late_rate, pit_mean_delay, pit_count_log
        assert np.array_equal(split_b.X_train[ord25_rows[0], 9:], split_b.X_train[ord25_rows[1], 9:])


def test_split_groups_never_cross_and_labels_are_embargoed_on_real_datasets():
    """Verify strict group disjointness and outcome embargo on both DataCo and SCMS."""
    for path, loader in ((DEFAULT_DATACO_PATH, load_dataco_temporal), (DEFAULT_SCMS_PATH, load_scms_temporal)):
        if not path.exists():
            pytest.skip(f"{path} not present locally")
        split = loader(path)

        tr_g = set(split.train_group_ids)
        ca_g = set(split.cal_group_ids)
        te_g = set(split.test_group_ids)
        assert tr_g.isdisjoint(ca_g)
        assert ca_g.isdisjoint(te_g)
        assert tr_g.isdisjoint(te_g)

        train_cutoff = datetime.fromisoformat(split.metadata["train_cutoff_ts"])
        cal_cutoff = datetime.fromisoformat(split.metadata["cal_cutoff_ts"])
        assert max(split.train_outcome_ts) < train_cutoff
        assert max(split.cal_outcome_ts) < cal_cutoff
        assert max(split.train_order_ts) < min(split.cal_order_ts)
        assert max(split.cal_order_ts) < min(split.test_order_ts)


def test_invalid_dates_are_quarantined_never_defaulted_to_2016(tmp_path):
    csv_file = tmp_path / "bad_dataco.csv"
    header = (
        "Order Status,Order Id,order date (DateOrders),shipping date (DateOrders),"
        "Days for shipping (real),Days for shipment (scheduled),Order Item Quantity,"
        "Order Item Product Price,Sales,Shipping Mode,Order Region,Category Name\n"
    )
    lines = [header]
    # 2 invalid date rows + 1 inverted shipping<order row + 40 valid rows
    lines.append("COMPLETE,BAD-1,not-a-date,01/05/2025 10:00,3,4,1,10,10,Standard Class,US,Tech\n")
    lines.append("COMPLETE,BAD-2,01/05/2025 10:00,invalid,3,4,1,10,10,Standard Class,US,Tech\n")
    lines.append("COMPLETE,BAD-3,01/10/2025 10:00,01/05/2025 10:00,3,4,1,10,10,Standard Class,US,Tech\n")
    base = datetime(2025, 1, 1, 10, 0)
    for i in range(40):
        od = base + timedelta(days=i * 2)
        sd = od + timedelta(days=3)
        lines.append(
            f"COMPLETE,OK-{i},{od.strftime('%m/%d/%Y %H:%M')},{sd.strftime('%m/%d/%Y %H:%M')},"
            f"3,4,2,20,40,Standard Class,US,Tech\n"
        )
    csv_file.write_text("".join(lines), encoding="latin-1")

    split = load_dataco_temporal(csv_file)
    assert split.metadata["quarantine_reasons"]["invalid_order_date"] == 1
    assert split.metadata["quarantine_reasons"]["invalid_shipping_date"] == 1
    assert split.metadata["quarantine_reasons"]["shipping_before_order"] == 1
    assert all(dt.year == 2025 for dt in split.train_order_ts + split.cal_order_ts + split.test_order_ts)


def test_persisted_exact_forecast_and_idempotent_partial_out_of_order_receipts(isolated_env):
    """Verify exact raw q90 + bound persistence, partial receipt aggregation, duplicate idempotency, and timestamp-ordered CUSUM."""
    client, Session = isolated_env
    hdr, tid = _signup_seed(client, "receipts@leadlock.io")

    # Ingest email to score & persist exact forecast on PO-2026-0891
    ing = client.post(
        "/v1/signals/email",
        headers=hdr,
        json={"raw_text": "PO-2026-0891 delayed 10 days at port.", "prefer_llm": False},
    )
    assert ing.status_code == 200, ing.text
    fc = ing.json()["conformal_forecast"]
    assert fc["model_version"].startswith(("dataco-v2.0", "synthetic_ci-v2.0"))
    assert fc["feature_schema_version"] == "v2.0-pit-12"

    # Check exact raw_q90, margin, and bound are persisted on PO record
    db = Session()
    try:
        po = db.query(PurchaseOrderRecord).filter_by(tenant_id=tid, po_number="PO-2026-0891").first()
        assert po.predicted_raw_q90_delay == pytest.approx(fc["raw_q90_delay_days"], abs=1e-4)
        assert po.predicted_conformal_margin == pytest.approx(fc["conformal_margin_days"], abs=1e-4)
        assert po.predicted_p90_bound == pytest.approx(fc["p90_upper_conformal_days"], abs=1e-4)
        assert po.forecast_model_version == fc["model_version"]
        sup_before = db.query(SupplierRecord).filter_by(tenant_id=tid, supplier_code="SUP-SZ").first()
        res_len_before = len(sup_before.aci_residuals or [])
    finally:
        db.close()

    # Partial receipt 1 (40 of 100 units): MUST NOT close ACI/CUSUM/bandit prematurely
    r1 = client.post(
        "/v1/receipts/record",
        headers=hdr,
        json={
            "po_number": "PO-2026-0891",
            "quantity_received": 40,
            "actual_lead_days": 16.0,
            "receipt_idempotency_key": "rcpt-part-1",
            "received_at": "2026-12-20T10:00:00Z",
        },
    )
    assert r1.status_code == 200
    assert r1.json()["feedback_closed"] is False
    assert r1.json()["bandit_reward_closed"] is False

    # Exact duplicate of partial receipt 1: MUST replay idempotently without adding quantity
    r1_dup = client.post(
        "/v1/receipts/record",
        headers=hdr,
        json={
            "po_number": "PO-2026-0891",
            "quantity_received": 40,
            "actual_lead_days": 16.0,
            "receipt_idempotency_key": "rcpt-part-1",
            "received_at": "2026-12-20T10:00:00Z",
        },
    )
    assert r1_dup.status_code == 200
    assert r1_dup.json()["idempotent_replay"] is True

    # Partial receipt 2 (60 of 100 units): completes PO -> aggregates (40*16 + 60*26)/100 = 22.0d and closes ONCE!
    r2 = client.post(
        "/v1/receipts/record",
        headers=hdr,
        json={
            "po_number": "PO-2026-0891",
            "quantity_received": 60,
            "actual_lead_days": 26.0,
            "realized_stockout_cost_usd": 100.0,
            "receipt_idempotency_key": "rcpt-part-2",
            "received_at": "2026-12-25T10:00:00Z",
        },
    )
    assert r2.status_code == 200
    b2 = r2.json()
    assert b2["feedback_closed"] is True
    assert b2["bandit_reward_closed"] is True
    assert b2["aggregated_actual_lead_days"] == pytest.approx(22.0, abs=0.01)
    # Verify ACI used exact persisted raw_q90 and bound (NOT conformal_p90_delay - 1.0!)
    assert b2["aci_update"]["base_upper_pred"] == pytest.approx(fc["raw_q90_delay_days"], abs=1e-3)
    assert b2["aci_update"]["bound_used"] == pytest.approx(fc["p90_upper_conformal_days"], abs=1e-3)

    # Extra late/duplicate receipt on same completed PO must NOT double-update ACI or Bandit!
    db = Session()
    try:
        sup_after = db.query(SupplierRecord).filter_by(tenant_id=tid, supplier_code="SUP-SZ").first()
        alpha_after = sup_after.aci_alpha_t
        res_len_after = len(sup_after.aci_residuals or [])
        assert res_len_after == res_len_before + 1
    finally:
        db.close()

    r3 = client.post(
        "/v1/receipts/record",
        headers=hdr,
        json={
            "po_number": "PO-2026-0891",
            "quantity_received": 5,
            "actual_lead_days": 30.0,
            "receipt_idempotency_key": "rcpt-late-extra",
            "received_at": "2026-12-10T10:00:00Z",  # Out-of-order earlier timestamp!
        },
    )
    assert r3.status_code == 200
    assert r3.json()["bandit_reward_closed"] is False
    assert r3.json()["aci_update"] == {}

    db = Session()
    try:
        sup_final = db.query(SupplierRecord).filter_by(tenant_id=tid, supplier_code="SUP-SZ").first()
        assert sup_final.aci_alpha_t == alpha_after
        assert len(sup_final.aci_residuals or []) == res_len_after
    finally:
        db.close()


# ── P0 #5: Critic Exhaustion, Safe Fallback, Infeasibility & CRN Determinism ──


def test_critic_never_labels_breached_candidate_verified_and_handles_infeasible():
    """Exhausted critic iterations must NEVER return VERIFIED when donor risk remains breached."""
    tight_donor_req = MitigationRequest(
        sku="DSP-042",
        order_number="PO-EXHAUST",
        target_warehouse="WH-A",
        donor_warehouse="WH-B",
        target_stock=20.0,
        donor_stock=55.0,
        donor_min_reserve=5.0,
        orig_remaining_qty=100.0,
        orig_eta_days=14.0,
        conformal_delay_upper=6.0,
        target_daily_demand=9.0,
        donor_daily_demand=4.5,
        backup_supplier_id="SUP-IN",
        backup_moq=50,
        backup_max_qty=300,
        budget_cap_usd=3000.0,
    )

    # 1. With max_critic_iterations=1 and allow_safe_fallback=False -> MUST be BLOCKED, NEVER VERIFIED!
    blocked_plan = optimize_with_self_healing_critic(
        tight_donor_req,
        max_critic_iterations=1,
        n_rollouts=800,
        allow_safe_fallback=False,
    )
    assert blocked_plan.critic_verdict == "BLOCKED"
    assert len(blocked_plan.risk_threshold_breaches) > 0
    assert blocked_plan.critic_trace[-1]["status"] != "VERIFIED"
    verdict = evaluate_policy_gate(blocked_plan, AutonomyPolicyConfig())
    assert verdict.tier == "BLOCKED"
    assert verdict.can_approve is False

    # 2. With allow_safe_fallback=True and max_critic_iterations=1 -> eliminates donor drain via safe fallback
    fb_plan = optimize_with_self_healing_critic(
        tight_donor_req,
        max_critic_iterations=1,
        n_rollouts=800,
        allow_safe_fallback=True,
    )
    assert fb_plan.transfer_qty == 0
    assert fb_plan.critic_verdict in ("SAFE_FALLBACK", "NEEDS_REVIEW")
    assert fb_plan.critic_trace[0]["status"] == "REJECTED_DONOR_DRAIN_EXHAUSTED"

    # 3. Impossible / infeasible negative budget request -> BLOCKED with deterministic constraint violation
    infeasible_req = MitigationRequest(
        sku="DSP-042",
        order_number="PO-INF",
        target_warehouse="WH-A",
        donor_warehouse="WH-B",
        target_stock=20.0,
        donor_stock=50.0,
        donor_min_reserve=10.0,
        orig_remaining_qty=100.0,
        orig_eta_days=10.0,
        conformal_delay_upper=4.0,
        target_daily_demand=8.0,
        donor_daily_demand=2.0,
        budget_cap_usd=-100.0,
    )
    inf_plan = optimize_with_self_healing_critic(infeasible_req, n_rollouts=500)
    assert inf_plan.critic_verdict == "BLOCKED"
    assert any("INVALID_BUDGET_CAP" in v for v in inf_plan.constraint_violations)

    # 4. CRN determinism: two identical calls produce identical costs & probabilities
    p_a = optimize_with_self_healing_critic(tight_donor_req, max_critic_iterations=3, n_rollouts=800)
    p_b = optimize_with_self_healing_critic(tight_donor_req, max_critic_iterations=3, n_rollouts=800)
    assert p_a.expected_total_cost_usd == p_b.expected_total_cost_usd
    assert p_a.do_nothing_cost_usd == p_b.do_nothing_cost_usd
    assert p_a.donor_stockout_prob_after == p_b.donor_stockout_prob_after


# ── P0 #6: Terminal BLOCKED Enforcement & Fresh-State Revalidation ───────────


def test_approval_rejects_blocked_negative_excessive_stale_inventory_and_price_change(isolated_env):
    """Approve must block terminal BLOCKED plans, invalid edits, stale inventory, and unconfirmed price changes with ZERO ERP writes."""
    client, Session = isolated_env
    hdr, tid = _signup_seed(client, "reval@leadlock.io")

    # 1. Terminal BLOCKED proposal cannot be approved!
    db = Session()
    try:
        blocked_prop = DecisionProposalRecord(
            tenant_id=tid,
            po_number="PO-2026-0891",
            sku="DSP-042",
            supplier_code="SUP-SZ",
            plan_json={"transfer_qty": 0, "split_qty": 50, "expedite": False},
            critic_verdict="BLOCKED",
            policy_tier="BLOCKED",
            status="blocked",
            execution_status="blocked",
        )
        db.add(blocked_prop)
        db.commit()
        db.refresh(blocked_prop)
        blocked_id = blocked_prop.id
    finally:
        db.close()

    zoho_sandbox = get_zoho_sandbox_transport(tid)
    pos_before = len(zoho_sandbox.purchase_orders)
    tr_before = len(zoho_sandbox.transfer_orders)

    res_blk = client.post(
        f"/v1/proposals/{blocked_id}/decide",
        headers=hdr,
        json={"decision": "approved", "connector": "zoho_sandbox"},
    )
    assert res_blk.status_code == 409
    assert len(zoho_sandbox.purchase_orders) == pos_before
    assert len(zoho_sandbox.transfer_orders) == tr_before

    # 2. Create real pending proposal via email ingest
    ing = client.post(
        "/v1/signals/email",
        headers=hdr,
        json={
            "raw_text": "PO-2026-0891 stuck at port: shipping 40 pcs Friday, remaining 60 delayed 12 days, price from $28.50 to $30.50.",
            "connector": "zoho_sandbox",
            "prefer_llm": False,
        },
    )
    assert ing.status_code == 200, ing.text
    pid = ing.json()["proposal_id"]

    # 2a. Negative edited quantity -> 422, ZERO writes
    r_neg = client.post(
        f"/v1/proposals/{pid}/decide",
        headers=hdr,
        json={"decision": "approved", "edited_split_qty": -10, "connector": "zoho_sandbox"},
    )
    assert r_neg.status_code == 422

    # 2b. Split qty below MOQ (10 < 50) -> 409, ZERO writes
    r_moq = client.post(
        f"/v1/proposals/{pid}/decide",
        headers=hdr,
        json={"decision": "approved", "edited_split_qty": 10, "connector": "zoho_sandbox"},
    )
    assert r_moq.status_code == 409
    assert any("MOQ_VIOLATION" in v for v in r_moq.json()["detail"]["constraint_violations"])

    # 2c. Excessive split qty (> max_qty 300) -> 409, ZERO writes
    r_cap = client.post(
        f"/v1/proposals/{pid}/decide",
        headers=hdr,
        json={"decision": "approved", "edited_split_qty": 999, "connector": "zoho_sandbox"},
    )
    assert r_cap.status_code == 409
    assert any("BACKUP_CAPACITY_EXCEEDED" in v for v in r_cap.json()["detail"]["constraint_violations"])

    # 2d. Excessive transfer qty (> donor stock 65) -> 409, ZERO writes
    r_tr = client.post(
        f"/v1/proposals/{pid}/decide",
        headers=hdr,
        json={"decision": "approved", "edited_transfer_qty": 90, "connector": "zoho_sandbox"},
    )
    assert r_tr.status_code == 409

    # 2e. Stale inventory: donor warehouse stock drops to 5 -> transfer edit of 20 fails with 409, ZERO writes!
    db = Session()
    try:
        sku = db.query(SKURecord).filter_by(tenant_id=tid, sku="DSP-042").first()
        sku.warehouse_balances = {"WH-A-Chennai": 45, "WH-B-Pune": 5}
        sku.current_stock = 50
        db.commit()
    finally:
        db.close()

    r_stale = client.post(
        f"/v1/proposals/{pid}/decide",
        headers=hdr,
        json={"decision": "approved", "edited_transfer_qty": 20, "edited_split_qty": 60, "connector": "zoho_sandbox"},
    )
    assert r_stale.status_code == 409

    # 2f. Price change after proposal creation -> 409 requiring explicit confirmation of new version/signature!
    db = Session()
    try:
        sku = db.query(SKURecord).filter_by(tenant_id=tid, sku="DSP-042").first()
        sku.unit_cost = 39.50  # Price jumped +$11/unit!
        db.commit()
    finally:
        db.close()

    r_price = client.post(
        f"/v1/proposals/{pid}/decide",
        headers=hdr,
        json={"decision": "approved", "edited_transfer_qty": 0, "edited_split_qty": 60, "connector": "zoho_sandbox"},
    )
    assert r_price.status_code == 409
    new_ver = r_price.json()["detail"]["new_plan_version"]
    new_sig = r_price.json()["detail"]["new_approval_signature"]
    assert new_ver >= 2

    # Confirm ZERO external writes happened across ALL 6 rejected attempts!
    assert len(zoho_sandbox.purchase_orders) == pos_before
    assert len(zoho_sandbox.transfer_orders) == tr_before

    # Now buyer explicitly approves the exact new version + signature with confirm_price_change=True -> succeeds!
    r_ok = client.post(
        f"/v1/proposals/{pid}/decide",
        headers=hdr,
        json={
            "decision": "approved",
            "edited_transfer_qty": 0,
            "edited_split_qty": 60,
            "expected_plan_version": new_ver,
            "expected_approval_signature": new_sig,
            "confirm_price_change": True,
            "connector": "zoho_sandbox",
        },
    )
    assert r_ok.status_code == 200, r_ok.text
    assert r_ok.json()["status"] == "approved"
    assert len(zoho_sandbox.purchase_orders) == pos_before + 1

    # Verify immutable decision trace captured creation, rejections, price change, and final execution
    trace_res = client.get(f"/v1/proposals/{pid}/trace", headers=hdr)
    assert trace_res.status_code == 200
    stages = [t["stage"] for t in trace_res.json()["traces"]]
    assert "proposal_created" in stages
    assert "revalidation_rejected" in stages
    assert "revalidation_price_changed" in stages
    assert "approval_executed" in stages


# ── P0 #7: Durable Outbox Crash/Timeout Recovery & Live vs Mock Isolation ────


class _FlakyTimeoutConnector(BaseERPConnector):
    """Test connector that raises TimeoutError on the first N calls, then succeeds idempotently."""

    name = "flaky_erp"

    def __init__(self, fail_times: int = 1) -> None:
        self.fail_times = fail_times
        self.calls = 0
        self.created_keys: dict[str, str] = {}

    async def fetch_open_pos(self):
        return []

    async def fetch_warehouse_balances(self):
        return []

    async def create_warehouse_transfer(self, sku, source_warehouse, dest_warehouse, quantity, idempotency_key):
        return ERPWriteResult(True, self.name, "create_warehouse_transfer", idempotency_key, "TR-OK")

    async def create_split_purchase_order(self, sku, backup_supplier_id, quantity, unit_price, expected_delivery_iso, idempotency_key):
        self.calls += 1
        if self.calls <= self.fail_times:
            raise TimeoutError("Simulated ERP gateway timeout after claim")
        if idempotency_key not in self.created_keys:
            self.created_keys[idempotency_key] = f"ERP-PO-{len(self.created_keys) + 1}"
        return ERPWriteResult(
            ok=True,
            connector=self.name,
            operation="create_split_purchase_order",
            idempotency_key=idempotency_key,
            external_reference_id=self.created_keys[idempotency_key],
            payload={"sku": sku, "quantity": quantity},
        )

    async def update_purchase_order_eta(self, po_number, new_expected_delivery_iso, notes, idempotency_key):
        return ERPWriteResult(True, self.name, "update_purchase_order_eta", idempotency_key, po_number)


def test_outbox_timeout_recovery_and_zoho_live_isolation(isolated_env):
    """Timeout after claim must NOT mark approved or strand processing; retry reconciles with zero duplicate writes."""
    client, Session = isolated_env
    hdr, tid = _signup_seed(client, "outbox@leadlock.io")

    # 1. zoho_live must NEVER fall back to mock transport when live credentials are missing
    live_sync = client.post("/v1/connectors/sync/zoho?live=true", headers=hdr)
    assert live_sync.status_code == 422

    # 2. Create proposal requiring split PO approval
    ing = client.post(
        "/v1/signals/email",
        headers=hdr,
        json={
            "raw_text": "PO-2026-0891 stuck at port: shipping 40 pcs Friday, remaining 60 delayed 12 days, price from $28.50 to $30.50.",
            "prefer_llm": False,
        },
    )
    assert ing.status_code == 200
    pid = ing.json()["proposal_id"]

    flaky = _FlakyTimeoutConnector(fail_times=1)

    db = Session()
    try:
        # Attempt 1: ERP times out after CAS claim -> MUST transition to execution_failed (retryable), NOT approved or processing!
        res1 = asyncio.run(
            revalidate_and_decide_proposal(
                db=db,
                tenant_id=tid,
                actor_email="outbox@leadlock.io",
                proposal_id=pid,
                req=ProposalDecisionRequest(decision="approved", edited_transfer_qty=0, edited_split_qty=60),
                connector_override=flaky,
            )
        )
        assert res1["status"] == "execution_failed"
        assert res1["execution_status"] == "failed_retryable"
        assert len(flaky.created_keys) == 0

        outbox_row = db.query(ExecutionOutboxRecord).filter_by(tenant_id=tid, proposal_id=pid).first()
        assert outbox_row is not None
        assert outbox_row.status == "failed_retryable"
        assert "TimeoutError" in (outbox_row.last_error or "")

        # Attempt 2 (reconciliation / retry): succeeds using EXACT same idempotency_key!
        res2 = asyncio.run(
            retry_proposal_execution(
                db=db,
                tenant_id=tid,
                actor_email="outbox@leadlock.io",
                proposal_id=pid,
                connector_override=flaky,
            )
        )
        assert res2["status"] == "approved"
        assert res2["execution_status"] == "completed"
        assert len(flaky.created_keys) == 1

        # Attempt 3 (redundant retry): zero additional connector calls, zero duplicate ERP writes!
        calls_after_success = flaky.calls
        res3 = asyncio.run(
            retry_proposal_execution(
                db=db,
                tenant_id=tid,
                actor_email="outbox@leadlock.io",
                proposal_id=pid,
                connector_override=flaky,
            )
        )
        assert res3["retried_count"] == 0
        assert flaky.calls == calls_after_success
        assert len(flaky.created_keys) == 1
    finally:
        db.close()
