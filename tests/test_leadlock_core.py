"""Comprehensive pytest suite for Leadlock Stack B (FastAPI + Neuro-Symbolic + Rust PyO3 + ERP Connectors)."""

from __future__ import annotations

import asyncio
import numpy as np
import pytest
from fastapi.testclient import TestClient

from api.main import app
from leadlock.connectors import GenericWebhookConnector, StandaloneCSVConnector, ZohoInventoryConnector, ZohoSandboxMockTransport
from leadlock.drift import audit_master_data, detect_supplier_cusum_drift
from leadlock.feedback import HumanPreferenceTracker, LinUCBBandit
from leadlock.forecast import OnlineACIState
from leadlock.graph import SupplyChainGraph
from leadlock.optimizer import (
    MitigationRequest,
    RUST_KERNEL_AVAILABLE,
    optimize_with_self_healing_critic,
    verify_plan_contracts,
)
from leadlock.parser import parse_supplier_email_deterministic
from leadlock.policy import AutonomyPolicyConfig, evaluate_policy_gate


def test_rust_kernel_is_loaded():
    assert RUST_KERNEL_AVAILABLE is True


def test_online_aci_recovers_coverage_under_shock():
    aci = OnlineACIState(target_alpha=0.10, gamma=0.08, window_size=40)
    aci.seed_residuals(np.zeros(40))
    # Inject sudden +5 day shock for 60 shipments
    hits_second_half = 0
    for i in range(60):
        res = aci.update(actual_delay=5.0, base_upper_pred=1.0)
        if i >= 20 and res["missed"] == 0.0:
            hits_second_half += 1
    assert hits_second_half / 40.0 >= 0.80
    assert aci.current_quantile_margin() >= 3.5


def test_cusum_detects_hidden_supplier_decay_earlier_than_rolling_avg():
    # 15 normal deliveries (0d delay) followed by sudden +3d decay
    residuals = [0.0] * 15 + [3.0] * 15
    res = detect_supplier_cusum_drift("SUP-SZ", residuals)
    assert res.alarm is True
    assert res.alarm_order_index is not None
    assert res.alarm_order_index <= 18
    assert res.orders_detected_earlier >= 3


def test_master_data_auditor_catches_stale_lead_time_and_invalid_allocation():
    report = audit_master_data(
        suppliers=[{"id": "S1", "name": "SlowCo", "lead_time_days": 10}],
        skus=[{
            "sku": "X-1",
            "current_stock": 50,
            "unit_cost": 30.0,
            "daily_demand": 10.0,
            "warehouse_balances": {"WH-A": 40, "WH-B": 30},  # 70 > 50 invalid!
            "backup_suppliers": [],
        }],
        completed_receipts_by_supplier={"S1": [15, 16, 17, 16, 18]},
    )
    codes = {i.code for i in report.issues}
    assert "STALE_LEAD_TIME" in codes
    assert "INVALID_ALLOCATION" in codes
    assert report.safe_for_autonomy is False


def test_blast_radius_graph_computes_single_source_hhi():
    g = SupplyChainGraph.from_snapshot(
        suppliers=[{"id": "S1", "name": "Shenzhen", "country": "China"}],
        skus=[
            {"sku": "A1", "primary_supplier_id": "S1", "unit_cost": 20.0, "stockout_cost_per_unit": 50.0, "daily_demand": 10.0, "warehouse_balances": {"WH-A": 40}, "backup_suppliers": []},
            {"sku": "A2", "primary_supplier_id": "S1", "unit_cost": 10.0, "stockout_cost_per_unit": 25.0, "daily_demand": 4.0, "warehouse_balances": {"WH-B": 90}, "backup_suppliers": [{"supplier_id": "S2"}]},
        ],
    )
    rep = g.country_blast_radius("China")
    assert rep.affected_skus == ["A1", "A2"]
    assert rep.single_sourced_skus == ["A1"]
    assert rep.daily_revenue_at_risk_usd == 600.0
    assert g.sku_concentration_hhi("A1") == 1.0
    assert g.sku_concentration_hhi("A2") < 0.7


def test_milp_and_critic_self_heal_donor_warehouse_drain():
    # Setup where donor WH has stock=55 and daily_demand=4.5 -> naive transfer of 40 drains WH-B!
    req = MitigationRequest(
        sku="DSP-042",
        order_number="PO-2026-0891",
        target_warehouse="WH-A",
        donor_warehouse="WH-B",
        target_stock=30.0,
        donor_stock=55.0,
        donor_min_reserve=5.0,  # Intentionally low initial reserve to trigger Critic self-healing!
        orig_remaining_qty=100.0,
        orig_eta_days=14.0,
        conformal_delay_upper=6.0,
        target_daily_demand=9.0,
        donor_daily_demand=4.5,
        unit_cost=28.5,
        stockout_cost_per_unit=70.0,
        backup_supplier_id="SUP-IN",
        backup_unit_cost_delta=3.5,
        backup_moq=50,
        backup_max_qty=300,
        backup_lead_days=5.0,
        budget_cap_usd=3000.0,
    )
    plan = optimize_with_self_healing_critic(req, n_rollouts=1500)
    assert plan.constraint_violations == []
    assert plan.critic_self_healed is True
    assert plan.critic_iterations >= 2
    assert plan.expected_savings_usd > 0
    if plan.split_qty > 0:
        assert plan.split_qty >= req.backup_moq


def test_parser_extracts_complex_email_and_flags_ambiguous():
    known = {"PO-2026-0891": {"unit_price": 28.50}}
    sig = parse_supplier_email_deterministic(
        "Hi, PO-2026-0891 stuck at port: shipping 40 pcs Friday, remaining 60 delayed 12 days, price from $28.50 to $30.50.",
        known_open_pos=known,
    )
    assert sig.po_number == "PO-2026-0891"
    assert sig.event_type == "partial_shipment"
    assert sig.partial_shipped_qty == 40
    assert sig.delayed_remaining_qty == 60
    assert sig.eta_slip_days == 12
    assert sig.unit_price_delta == 2.0
    assert sig.extraction_confidence >= 0.85

    ambig = parse_supplier_email_deterministic(
        "Hey, might be delayed a few days, not sure yet, checking with factory.",
        known_open_pos=known,
    )
    assert ambig.needs_human_clarification is True
    assert ambig.extraction_confidence < 0.70


def test_policy_gate_enforces_tier0_vs_tier1():
    req = MitigationRequest(
        sku="X", order_number="PO-1", target_warehouse="WH-A", donor_warehouse="WH-B",
        target_stock=20, donor_stock=120, donor_min_reserve=20, orig_remaining_qty=80,
        orig_eta_days=8, conformal_delay_upper=3, target_daily_demand=6, donor_daily_demand=1,
        backup_supplier_id=None, expedite_flat_cost=900,
    )
    plan = optimize_with_self_healing_critic(req, n_rollouts=800)
    pol = AutonomyPolicyConfig(max_auto_transfer_cost_usd=500.0, max_auto_transfer_units=100)

    # Clean high-confidence transfer -> Tier 0 Auto
    v_auto = evaluate_policy_gate(plan, pol, signal_confidence=0.95, price_delta_usd=0.0, data_health_score=92.0)
    assert v_auto.tier == "TIER_0_AUTO"
    assert v_auto.requires_human_approval is False

    # Same plan with price variance -> forced Tier 1 Approval!
    v_price = evaluate_policy_gate(plan, pol, signal_confidence=0.95, price_delta_usd=2.0, data_health_score=92.0)
    assert v_price.tier == "TIER_1_APPROVAL"
    assert v_price.requires_human_approval is True


def test_linucb_bandit_learns_best_arm():
    bandit = LinUCBBandit(alpha_ucb=0.25)
    ctx = bandit.build_context(unit_cost=40.0, stockout_cost_per_unit=120.0, supplier_cusum=6.0, days_of_stock=4.0, conformal_delay_upper=8.0)
    # Teach bandit that arm 3 gives high reward and arm 0 gives negative reward in this context
    for _ in range(15):
        bandit.update(3, ctx, reward=0.9)
        bandit.update(0, ctx, reward=-0.8)
        bandit.update(1, ctx, reward=0.1)
        bandit.update(2, ctx, reward=0.3)
    chosen = bandit.select_arm(ctx, explore=False)
    assert chosen.index == 3


def test_zoho_connector_sandbox_end_to_end_idempotent():
    async def _run():
        transport = ZohoSandboxMockTransport()
        zoho = ZohoInventoryConnector(transport=transport)
        pos = await zoho.fetch_open_pos()
        assert len(pos) == 1
        assert pos[0]["purchaseorder_number"] == "PO-2026-0891"

        r1 = await zoho.create_warehouse_transfer("DSP-042", "WH-B-Pune", "WH-A-Chennai", 30, "idem-key-1")
        r2 = await zoho.create_warehouse_transfer("DSP-042", "WH-B-Pune", "WH-A-Chennai", 30, "idem-key-1")
        assert r1.ok and r2.ok
        assert r1.external_reference_id == r2.external_reference_id
        assert len(transport.transfer_orders) == 1  # Strictly idempotent!

        sp = await zoho.create_split_purchase_order("DSP-042", "SUP-IN", 50, 32.0, "2026-12-28", "idem-split-1")
        assert sp.ok and sp.external_reference_id.startswith("ZOHO-PO-")

    asyncio.run(_run())


def test_csv_connector_handles_zero_and_nonzero_rows_together():
    csv_text = "sku,name,current_stock,unit_cost,daily_demand\nSKU-0,Out Item,0,12.5,5\nSKU-1,In Stock,120,8.0,10\n"
    rows = StandaloneCSVConnector.parse_inventory_csv(csv_text)
    assert len(rows) == 2
    assert rows[0]["current_stock"] == 0
    assert rows[1]["current_stock"] == 120


def test_scms_b2b_conformal_recovers_coverage():
    from leadlock.data_loader import DEFAULT_SCMS_PATH, load_scms_temporal
    from leadlock.forecast import ConformalDelayForecaster

    if not DEFAULT_SCMS_PATH.exists():
        pytest.skip("SCMS dataset not downloaded locally")
    split = load_scms_temporal()
    assert split.metadata["total_valid_orders"] >= 4000
    assert split.metadata["quarantined_rows"] >= 5000  # RDC stock draws & missing PO dates quarantined
    m = ConformalDelayForecaster(target_alpha=0.10, model_tag="scms")
    m.fit(split, shock_days=14.0)
    res = m.evaluate_out_of_time(split, shock_days=14.0)
    assert res["nominal_static_conformal_coverage"] >= 0.85
    assert res["shock_online_aci_coverage"] > res["shock_static_conformal_coverage"] + 0.25
    assert res["shock_delayed_label_replay"] is True


def test_fastapi_full_zoho_email_to_approval_to_rl_close_lifecycle(tmp_path):
    from sqlalchemy.orm import sessionmaker
    from api.database import create_db_engine, get_db, init_db

    test_engine = create_db_engine(f"sqlite:///{tmp_path}/test_e2e.db")
    init_db(test_engine)
    TestSession = sessionmaker(autocommit=False, autoflush=False, bind=test_engine, future=True)

    def _override_get_db():
        db = TestSession()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_get_db
    try:
        with TestClient(app) as client:
            su = client.post(
                "/v1/auth/signup",
                json={
                    "email": "ops@e2e.example",
                    "password": "securepassword123",
                    "full_name": "E2E Owner",
                    "workspace_name": "E2E Manufacturing",
                },
            )
            assert su.status_code == 201, su.text
            headers = {"Authorization": f"Bearer {su.json()['access_token']}"}

            seed = client.post("/v1/demo/seed", headers=headers)
            assert seed.status_code == 200

            # 1. Ingest messy supplier email -> triggers Conformal ML + MILP + Rust Critic + Policy Gate
            ingest = client.post(
                "/v1/signals/email",
                headers=headers,
                json={
                    "sender_email": "dispatch@shenzhen-elec.example",
                    "raw_text": "PO-2026-0891 stuck at port: shipping 40 pcs Friday, remaining 60 delayed 12 days, price from $28.50 to $30.50.",
                    "idempotency_key": "e2e-email-001",
                    "connector": "zoho_sandbox",
                    "prefer_llm": False,
                },
            )
            assert ingest.status_code == 200, ingest.text
            data = ingest.json()
            assert data["parsed"]["po_number"] == "PO-2026-0891"
            assert data["mitigation_plan"]["constraint_violations"] == []
            assert data["policy_verdict"]["tier"] == "TIER_1_APPROVAL"
            pid = data["proposal_id"]

            # 2. Idempotent replay of exact same email must not create duplicate proposal
            replay = client.post(
                "/v1/signals/email",
                headers=headers,
                json={
                    "raw_text": "PO-2026-0891 stuck at port: shipping 40 pcs Friday, remaining 60 delayed 12 days, price from $28.50 to $30.50.",
                    "idempotency_key": "e2e-email-001",
                    "prefer_llm": False,
                },
            )
            assert replay.json()["idempotent_replay"] is True

            # 3. Buyer clicks 1-click Approve -> writes backup PO back to Zoho sandbox
            dec = client.post(
                f"/v1/proposals/{pid}/decide",
                headers=headers,
                json={"decision": "approved", "connector": "zoho_sandbox"},
            )
            assert dec.status_code == 200
            assert dec.json()["status"] == "approved"

            # 4. Actual delivery lands -> closes Online ACI + CUSUM + LinUCB Bandit RL reward!
            rec = client.post(
                "/v1/receipts/record",
                headers=headers,
                json={
                    "po_number": "PO-2026-0891",
                    "quantity_received": 100,
                    "actual_lead_days": 22.0,
                    "realized_stockout_cost_usd": 120.0,
                },
            )
            assert rec.status_code == 200
            assert rec.json()["bandit_reward_closed"] is True
            assert rec.json()["cusum_drift"]["alarm"] is True

            # 5. Master-data audit & blast-radius endpoints
            audit = client.get("/v1/audit/master-data", headers=headers)
            assert audit.status_code == 200
            assert "score" in audit.json()

            blast = client.get("/v1/graph/blast-radius?country=China", headers=headers)
            assert blast.status_code == 200
            assert "DSP-042" in blast.json()["affected_skus"]
    finally:
        app.dependency_overrides.clear()

