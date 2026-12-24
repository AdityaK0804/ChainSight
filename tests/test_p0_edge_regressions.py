"""Surgical P0 Edge Regression Tests: Outbox Race/Lease/Crash, PIT Sibling Order Edge, & Live Completed-PO / Frozen Bound."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from api.database import create_db_engine, get_db, init_db
from api.main import app
from api.models import (
    ExecutionOutboxRecord,
    POForecastVersionRecord,
    PurchaseOrderRecord,
    SKURecord,
    SupplierRecord,
)
from api.services.execution import dispatch_outbox_item, enqueue_outbox_action
from api.services.feedback import record_receipt_and_close_feedback
from api.services.forecasting import build_live_order_feature_input, score_and_persist_po_forecast
from leadlock.connectors import BaseERPConnector, ERPWriteResult
from leadlock.data_loader import RawOrderRow, build_point_in_time_split


class _IdempotentSlowERP(BaseERPConnector):
    """Fake idempotent ERP connector that pauses briefly and returns the same external ref per key."""

    name = "fake_idempotent_erp"

    def __init__(self, delay_s: float = 0.05) -> None:
        self.delay_s = delay_s
        self.transfer_calls = 0
        self.refs: dict[str, str] = {}

    async def fetch_open_pos(self):
        return []

    async def fetch_warehouse_balances(self):
        return []

    async def create_warehouse_transfer(self, sku, source_warehouse, dest_warehouse, quantity, idempotency_key):
        self.transfer_calls += 1
        await asyncio.sleep(self.delay_s)
        if idempotency_key not in self.refs:
            self.refs[idempotency_key] = f"ERP-TR-{len(self.refs) + 1}"
        return ERPWriteResult(
            ok=True,
            connector=self.name,
            operation="create_warehouse_transfer",
            idempotency_key=idempotency_key,
            external_reference_id=self.refs[idempotency_key],
            payload={"sku": sku, "source": source_warehouse, "dest": dest_warehouse, "quantity": quantity},
        )

    async def create_split_purchase_order(self, sku, backup_supplier_id, quantity, unit_price, expected_delivery_iso, idempotency_key):
        return ERPWriteResult(True, self.name, "create_split_purchase_order", idempotency_key, "ERP-PO-1")

    async def update_purchase_order_eta(self, po_number, new_expected_delivery_iso, notes, idempotency_key):
        return ERPWriteResult(True, self.name, "update_purchase_order_eta", idempotency_key, po_number)


# ── 1. P0 OUTBOX RACE: Atomic CAS Claim, Lease Rejection, Crash Recovery & Fencing ──


def test_outbox_concurrent_retry_race_mutates_mirror_only_once(tmp_path):
    """Two concurrent sessions retrying the same failed_retryable outbox row must transfer 10 ONLY ONCE (A=10, B=90)."""
    engine = create_db_engine(f"sqlite:///{tmp_path}/outbox_race.db")
    init_db(engine)
    Session = sessionmaker(autocommit=False, autoflush=False, bind=engine, future=True)

    db0 = Session()
    try:
        sku = SKURecord(
            tenant_id="t1",
            sku="SKU-RACE",
            name="Race Item",
            primary_supplier_code="SUP-1",
            current_stock=100,
            warehouse_balances={"A": 0, "B": 100},
        )
        db0.add(sku)
        item = enqueue_outbox_action(
            db=db0,
            tenant_id="t1",
            proposal_id=1,
            action_type="warehouse_transfer",
            connector_mode="standalone_csv",
            idempotency_key="tr-race-1",
            payload={"sku": "SKU-RACE", "source_warehouse": "B", "dest_warehouse": "A", "quantity": 10},
        )
        item.status = "failed_retryable"
        item.attempts = 1
        db0.commit()
        item_id = item.id
    finally:
        db0.close()

    erp = _IdempotentSlowERP(delay_s=0.06)

    async def _run_concurrent():
        # Two separate SQLAlchemy sessions both holding the same failed_retryable outbox row
        s1 = Session()
        s2 = Session()
        try:
            row1 = s1.query(ExecutionOutboxRecord).filter_by(id=item_id).first()
            row2 = s2.query(ExecutionOutboxRecord).filter_by(id=item_id).first()

            res1, res2 = await asyncio.gather(
                dispatch_outbox_item(s1, row1, connector_override=erp, lease_ttl_seconds=60),
                dispatch_outbox_item(s2, row2, connector_override=erp, lease_ttl_seconds=60),
            )
            return res1, res2
        finally:
            s1.close()
            s2.close()

    (ok1, wb1), (ok2, wb2) = asyncio.run(_run_concurrent())

    # Strictly ONE wins; the concurrent loser is rejected while in_flight (zero second ERP call!)
    assert [ok1, ok2].count(True) == 1
    assert [ok1, ok2].count(False) == 1
    loser_wb = wb2 if ok1 else wb1
    assert loser_wb.get("in_flight_rejected") is True
    assert erp.transfer_calls == 1

    check_db = Session()
    try:
        sku_after = check_db.query(SKURecord).filter_by(tenant_id="t1", sku="SKU-RACE").first()
        outbox_after = check_db.query(ExecutionOutboxRecord).filter_by(id=item_id).first()
        assert sku_after.warehouse_balances == {"A": 10, "B": 90}
        assert outbox_after.status == "succeeded"
        assert outbox_after.mirror_applied is True
    finally:
        check_db.close()


def test_outbox_crash_after_remote_success_live_rejection_and_stale_lease_recovery(tmp_path):
    """Crash after remote success leaves lease in_flight; live retry rejected; expired lease recovers & mutates mirror once."""
    engine = create_db_engine(f"sqlite:///{tmp_path}/outbox_crash.db")
    init_db(engine)
    Session = sessionmaker(autocommit=False, autoflush=False, bind=engine, future=True)

    t0 = datetime(2026, 12, 23, 10, 0, 0, tzinfo=timezone.utc)
    clock = {"now": t0}

    db0 = Session()
    try:
        db0.add(
            SKURecord(
                tenant_id="t1",
                sku="SKU-CRASH",
                name="Crash Item",
                primary_supplier_code="SUP-1",
                current_stock=100,
                warehouse_balances={"A": 0, "B": 100},
            )
        )
        item = enqueue_outbox_action(
            db=db0,
            tenant_id="t1",
            proposal_id=2,
            action_type="warehouse_transfer",
            connector_mode="standalone_csv",
            idempotency_key="tr-crash-1",
            payload={"sku": "SKU-CRASH", "source_warehouse": "B", "dest_warehouse": "A", "quantity": 10},
        )
        db0.commit()
        item_id = item.id
    finally:
        db0.close()

    erp = _IdempotentSlowERP(delay_s=0.01)

    async def _scenario():
        # 1. Worker 1 claims row, remote ERP succeeds, then Worker 1 crashes BEFORE local finalization commit
        s1 = Session()
        try:
            row1 = s1.query(ExecutionOutboxRecord).filter_by(id=item_id).first()
            with pytest.raises(RuntimeError, match="Simulated worker crash"):
                await dispatch_outbox_item(
                    s1,
                    row1,
                    connector_override=erp,
                    lease_ttl_seconds=30,
                    now_fn=lambda: clock["now"],
                    fail_before_final_commit=True,
                )
        finally:
            s1.close()

        # Remote succeeded once, but local DB is still in_flight & mirror untouched (A=0, B=100)
        assert erp.transfer_calls == 1
        s_chk = Session()
        try:
            assert s_chk.query(SKURecord).filter_by(tenant_id="t1", sku="SKU-CRASH").first().warehouse_balances == {"A": 0, "B": 100}
            ob = s_chk.query(ExecutionOutboxRecord).filter_by(id=item_id).first()
            assert ob.status == "in_flight"
            assert ob.mirror_applied is False
        finally:
            s_chk.close()

        # 2. Live retry at t0 + 10s (before 30s lease expiry) MUST be rejected with zero ERP calls!
        clock["now"] = t0 + timedelta(seconds=10)
        s2 = Session()
        try:
            row2 = s2.query(ExecutionOutboxRecord).filter_by(id=item_id).first()
            ok_live, wb_live = await dispatch_outbox_item(
                s2, row2, connector_override=erp, lease_ttl_seconds=30, now_fn=lambda: clock["now"]
            )
            assert ok_live is False
            assert wb_live.get("in_flight_rejected") is True
            assert erp.transfer_calls == 1
        finally:
            s2.close()

        # 3. Stale lease recovery at t0 + 45s (lease expired!) succeeds & applies mirror ONCE (A=10, B=90)
        clock["now"] = t0 + timedelta(seconds=45)
        s3 = Session()
        try:
            row3 = s3.query(ExecutionOutboxRecord).filter_by(id=item_id).first()
            ok_rec, wb_rec = await dispatch_outbox_item(
                s3, row3, connector_override=erp, lease_ttl_seconds=30, now_fn=lambda: clock["now"]
            )
            assert ok_rec is True
            assert wb_rec["external_reference_id"] == "ERP-TR-1"
            assert erp.transfer_calls == 2  # Idempotent replay returned same external ref
        finally:
            s3.close()

        # 4. Replay after success is a pure no-op (zero ERP calls, balances unchanged A=10, B=90)
        s4 = Session()
        try:
            row4 = s4.query(ExecutionOutboxRecord).filter_by(id=item_id).first()
            ok_after, wb_after = await dispatch_outbox_item(
                s4, row4, connector_override=erp, lease_ttl_seconds=30, now_fn=lambda: clock["now"]
            )
            assert ok_after is True
            assert wb_after.get("idempotent_replay") is True
            assert erp.transfer_calls == 2
            assert s4.query(SKURecord).filter_by(tenant_id="t1", sku="SKU-CRASH").first().warehouse_balances == {"A": 10, "B": 90}
        finally:
            s4.close()

    asyncio.run(_scenario())


def test_outbox_zombie_worker_fencing_prevents_double_mirror_mutation(tmp_path):
    """If Worker 1 stalls past lease expiry and Worker 2 recovers & commits, Worker 1 waking up must be fenced off (A=10, B=90)."""
    engine = create_db_engine(f"sqlite:///{tmp_path}/outbox_zombie.db")
    init_db(engine)
    Session = sessionmaker(autocommit=False, autoflush=False, bind=engine, future=True)

    t0 = datetime(2026, 12, 23, 12, 0, 0, tzinfo=timezone.utc)
    clock = {"now": t0}

    db0 = Session()
    try:
        db0.add(
            SKURecord(
                tenant_id="t1",
                sku="SKU-ZOMBIE",
                name="Zombie Item",
                primary_supplier_code="SUP-1",
                current_stock=100,
                warehouse_balances={"A": 0, "B": 100},
            )
        )
        item = enqueue_outbox_action(
            db=db0,
            tenant_id="t1",
            proposal_id=3,
            action_type="warehouse_transfer",
            connector_mode="standalone_csv",
            idempotency_key="tr-zombie-1",
            payload={"sku": "SKU-ZOMBIE", "source_warehouse": "B", "dest_warehouse": "A", "quantity": 10},
        )
        db0.commit()
        item_id = item.id
    finally:
        db0.close()

    w1_in_erp = asyncio.Event()
    release_w1 = asyncio.Event()

    class _ControllableERP(_IdempotentSlowERP):
        async def create_warehouse_transfer(self, sku, source_warehouse, dest_warehouse, quantity, idempotency_key):
            self.transfer_calls += 1
            if self.transfer_calls == 1:
                w1_in_erp.set()
                await release_w1.wait()  # Worker 1 stalls past its lease expiry!
            return ERPWriteResult(
                ok=True,
                connector=self.name,
                operation="create_warehouse_transfer",
                idempotency_key=idempotency_key,
                external_reference_id="ERP-TR-Z1",
            )

    erp = _ControllableERP(delay_s=0.0)

    async def _run_zombie():
        s1 = Session()
        s2 = Session()
        try:
            row1 = s1.query(ExecutionOutboxRecord).filter_by(id=item_id).first()
            task_w1 = asyncio.create_task(
                dispatch_outbox_item(s1, row1, connector_override=erp, lease_ttl_seconds=30, now_fn=lambda: clock["now"])
            )
            await w1_in_erp.wait()

            # Advance clock past Worker 1's 30s lease; Worker 2 claims stale lease with NEW token & commits A=10, B=90!
            clock["now"] = t0 + timedelta(seconds=60)
            row2 = s2.query(ExecutionOutboxRecord).filter_by(id=item_id).first()
            ok2, _ = await dispatch_outbox_item(
                s2, row2, connector_override=erp, lease_ttl_seconds=30, now_fn=lambda: clock["now"]
            )
            assert ok2 is True

            # Now Worker 1 wakes up from ERP and tries to finalize with its stale fencing token -> MUST BE FENCED!
            release_w1.set()
            ok1, wb1 = await task_w1
            assert ok1 is False
            assert wb1.get("stale_lease_rejected") is True
        finally:
            s1.close()
            s2.close()

    asyncio.run(_run_zombie())

    s_chk = Session()
    try:
        assert s_chk.query(SKURecord).filter_by(tenant_id="t1", sku="SKU-ZOMBIE").first().warehouse_balances == {"A": 10, "B": 90}
    finally:
        s_chk.close()


# ── 2. PIT ORDER EDGE: Later Sibling Timestamp Cannot Drain Outcome Heap Ahead of Earlier Group ──


def test_pit_later_sibling_timestamp_cannot_leak_into_earlier_group_and_group_embargo():
    """Exact synthetic repro: P(day 0->8), A(lines day 1 & day 10), B(day 2->6). B must NOT see P."""
    base = datetime(2025, 1, 1, 9, 0)

    def _build(p_delay: float):
        rows = [
            # Group P: placed day 0, outcome day 8
            RawOrderRow("P", base, base + timedelta(days=8), 4.0, p_delay, 1 if p_delay > 0 else 0, "Standard Class", "Asia", "Tech", 5, 20, 100),
            # Group A: sibling lines placed day 1 AND day 10, completion day 12
            RawOrderRow("A", base + timedelta(days=1), base + timedelta(days=6), 4.0, 1.0, 1, "Standard Class", "Asia", "Tech", 5, 20, 100),
            RawOrderRow("A", base + timedelta(days=10), base + timedelta(days=12), 4.0, 1.0, 1, "Standard Class", "Asia", "Tech", 5, 20, 100),
            # Group B: placed day 2, outcome day 6 (MUST NOT see P whose outcome is day 8!)
            RawOrderRow("B", base + timedelta(days=2), base + timedelta(days=6), 4.0, 0.0, 0, "Standard Class", "Asia", "Tech", 5, 20, 100),
        ]
        # Add chronological padding groups (days 20..120) so train/cal/test splits form cleanly,
        # including one multi-line group whose line 1 finishes early but line 2 finishes past train cutoff!
        for k in range(20, 60):
            od = base + timedelta(days=k * 2)
            rows.append(
                RawOrderRow(f"PAD-{k:02d}", od, od + timedelta(days=3), 4.0, 0.0, 0, "Standard Class", "Asia", "Tech", 2, 20, 40)
            )
        return build_point_in_time_split(rows, "pit-edge", ("Standard Class",))

    sp0 = _build(0.0)
    sp99 = _build(99.0)

    b_idx_0 = sp0.train_group_ids.index("B")
    b_idx_99 = sp99.train_group_ids.index("B")

    # B placed on day 2 must see count=0 and identical mean delay (0.0) regardless of P's day-8 outcome!
    assert sp0.train_inputs[b_idx_0].pit_corridor_mode_count == 0.0
    assert sp99.train_inputs[b_idx_99].pit_corridor_mode_count == 0.0
    assert sp0.train_inputs[b_idx_0].pit_corridor_mode_mean_delay == 0.0
    assert sp99.train_inputs[b_idx_99].pit_corridor_mode_mean_delay == 0.0
    assert np.array_equal(sp0.X_train[b_idx_0], sp99.X_train[b_idx_99])

    # Verify group-level embargo: if a group has one early line and one late line crossing train cutoff, ALL lines of that group are embargoed
    rows_emb = []
    for k in range(30):
        od = base + timedelta(days=k * 2)
        if k == 16:  # Right before 60% train cutoff
            # Line 1 finishes before cutoff, line 2 finishes way past cutoff -> ENTIRE group must be embargoed!
            rows_emb.append(RawOrderRow("STRADDLE", od, od + timedelta(days=1), 4.0, 0.0, 0, "Standard Class", "Asia", "Tech", 2, 20, 40))
            rows_emb.append(RawOrderRow("STRADDLE", od, od + timedelta(days=40), 4.0, 2.0, 1, "Standard Class", "Asia", "Tech", 2, 20, 40))
        else:
            rows_emb.append(RawOrderRow(f"G-{k:02d}", od, od + timedelta(days=1), 4.0, 0.0, 0, "Standard Class", "Asia", "Tech", 2, 20, 40))
    sp_emb = build_point_in_time_split(rows_emb, "emb-edge", ("Standard Class",))
    assert "STRADDLE" not in sp_emb.train_group_ids
    assert "STRADDLE" not in sp_emb.cal_group_ids


# ── 3. LIVE TRAIN/SERVE SKEW: Completed-PO Only History & Frozen Order-Time ACI Bounds ──


def test_live_pit_history_excludes_incomplete_partial_po_and_freezes_order_time_bound(tmp_path):
    """Incomplete prior PO (10/100 received) must NOT count as completed; email rescore must NOT overwrite frozen ACI bound."""
    engine = create_db_engine(f"sqlite:///{tmp_path}/live_skew.db")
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
            su = client.post(
                "/v1/auth/signup",
                json={
                    "email": "skew@leadlock.io",
                    "password": "strongpassword123",
                    "full_name": "Skew Tester",
                    "workspace_name": "Skew Corp",
                },
            )
            assert su.status_code == 201
            hdr = {"Authorization": f"Bearer {su.json()['access_token']}"}
            tid = su.json()["user"]["tenant_id"]

            assert client.post(
                "/v1/suppliers",
                headers=hdr,
                json={"supplier_code": "SUP-1", "name": "Shenzhen", "country": "China", "quoted_lead_time_days": 10},
            ).status_code == 201
            assert client.post(
                "/v1/skus",
                headers=hdr,
                json={
                    "sku": "SKU-1",
                    "name": "Sensor",
                    "category": "Electronics",
                    "primary_supplier_code": "SUP-1",
                    "current_stock": 100,
                    "unit_cost": 25.0,
                    "stockout_cost_per_unit": 65.0,
                    "daily_demand": 8.0,
                    "warehouse_balances": {"WH-A": 40, "WH-B": 60},
                },
            ).status_code == 201

            day0 = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)
            day5 = day0 + timedelta(days=5)
            day10 = day0 + timedelta(days=10)
            day12 = day0 + timedelta(days=12)
            day13 = day0 + timedelta(days=13)

            # Create prior PO (quantity=100) on day 0
            r_p1 = client.post(
                "/v1/orders",
                headers=hdr,
                json={
                    "po_number": "PO-2026-2001",
                    "sku": "SKU-1",
                    "supplier_code": "SUP-1",
                    "target_warehouse": "WH-A",
                    "shipping_mode": "Standard Class",
                    "quantity": 100,
                    "unit_price": 25.0,
                    "scheduled_days": 10,
                    "order_placed_at": day0.isoformat(),
                },
            )
            assert r_p1.status_code == 201

            # Record ONLY a 10-unit partial receipt on day 5 (plus duplicate!) -> PO-2026-2001 is INCOMPLETE (10/100)
            for _ in range(2):
                rr = client.post(
                    "/v1/receipts/record",
                    headers=hdr,
                    json={
                        "po_number": "PO-2026-2001",
                        "quantity_received": 10,
                        "actual_lead_days": 20.0,
                        "receipt_idempotency_key": "prior-part-1",
                        "received_at": day5.isoformat(),
                    },
                )
                assert rr.status_code == 200

            # Create next PO on day 10 -> completed-PO history count MUST be 0.0 (NOT 1.0!)
            r_p2 = client.post(
                "/v1/orders",
                headers=hdr,
                json={
                    "po_number": "PO-2026-2002",
                    "sku": "SKU-1",
                    "supplier_code": "SUP-1",
                    "target_warehouse": "WH-A",
                    "shipping_mode": "Standard Class",
                    "quantity": 100,
                    "unit_price": 25.0,
                    "scheduled_days": 10,
                    "order_placed_at": day10.isoformat(),
                },
            )
            assert r_p2.status_code == 201
            frozen_raw_q90 = r_p2.json()["predicted_raw_q90_delay"]
            frozen_bound = r_p2.json()["predicted_p90_bound"]
            assert frozen_raw_q90 is not None and frozen_bound is not None

            db = Session()
            try:
                po_next = db.query(PurchaseOrderRecord).filter_by(tenant_id=tid, po_number="PO-2026-2002").first()
                sku = db.query(SKURecord).filter_by(tenant_id=tid, sku="SKU-1").first()
                sup = db.query(SupplierRecord).filter_by(tenant_id=tid, supplier_code="SUP-1").first()

                feat_day10 = build_live_order_feature_input(db, tid, po_next, sku, sup, as_of_ts=day10)
                assert feat_day10.pit_corridor_mode_count == 0.0
            finally:
                db.close()

            # Complete PO-2026-2001 on day 12 with remaining 90 units (lead_days=14.0 -> weighted avg = (10*20+90*14)/100 = 14.6d, delay=+4.6d)
            r_fin = client.post(
                "/v1/receipts/record",
                headers=hdr,
                json={
                    "po_number": "PO-2026-2001",
                    "quantity_received": 90,
                    "actual_lead_days": 14.0,
                    "receipt_idempotency_key": "prior-part-2",
                    "received_at": day12.isoformat(),
                },
            )
            assert r_fin.status_code == 200
            assert r_fin.json()["feedback_closed"] is True

            db = Session()
            try:
                po_next = db.query(PurchaseOrderRecord).filter_by(tenant_id=tid, po_number="PO-2026-2002").first()
                sku = db.query(SKURecord).filter_by(tenant_id=tid, sku="SKU-1").first()
                sup = db.query(SupplierRecord).filter_by(tenant_id=tid, supplier_code="SUP-1").first()

                # Point-in-time on day 10 STILL sees count=0 (day-12 completion is in the future!)
                feat_still_day10 = build_live_order_feature_input(db, tid, po_next, sku, sup, as_of_ts=day10)
                assert feat_still_day10.pit_corridor_mode_count == 0.0

                # Point-in-time on day 13 sees count=1 with exact weighted delay (+4.6d smoothed by prior weight 10)
                feat_day13 = build_live_order_feature_input(db, tid, po_next, sku, sup, as_of_ts=day13)
                assert feat_day13.pit_corridor_mode_count == 1.0
                expected_smoothed_delay = (4.6 + 10.0 * 0.0) / 11.0
                assert feat_day13.pit_corridor_mode_mean_delay == pytest.approx(expected_smoothed_delay, abs=1e-4)

                # Shift supplier ACI residuals sharply upward BEFORE a supplier email arrives for PO-2026-2002
                sup.aci_residuals = [12.0] * 40
                sup.aci_alpha_t = 0.05
                db.commit()
            finally:
                db.close()

            # Supplier email arrives for PO-2026-2002 -> triggers rescoring (version=2) with wide margin (~12d),
            # MUST NOT overwrite frozen order-time ACI baseline (version=1)!
            em = client.post(
                "/v1/signals/email",
                headers=hdr,
                json={"raw_text": "PO-2026-2002 delayed 10 days at port.", "prefer_llm": False},
            )
            assert em.status_code == 200, em.text
            rescore_bound = em.json()["conformal_forecast"]["p90_upper_conformal_days"]
            assert rescore_bound > frozen_bound + 5.0  # Rescore clearly widened!

            db = Session()
            try:
                po_next = db.query(PurchaseOrderRecord).filter_by(tenant_id=tid, po_number="PO-2026-2002").first()
                # Frozen order-time fields MUST remain untouched!
                assert po_next.predicted_raw_q90_delay == pytest.approx(frozen_raw_q90, abs=1e-4)
                assert po_next.predicted_p90_bound == pytest.approx(frozen_bound, abs=1e-4)

                versions = (
                    db.query(POForecastVersionRecord)
                    .filter_by(tenant_id=tid, po_number="PO-2026-2002")
                    .order_by(POForecastVersionRecord.version.asc())
                    .all()
                )
                assert len(versions) == 2
                assert versions[0].source == "order_placement" and versions[0].is_aci_baseline_frozen is True
                assert versions[1].source == "supplier_email_rescore" and versions[1].is_aci_baseline_frozen is False
                assert versions[1].p90_bound == pytest.approx(rescore_bound, abs=1e-4)
            finally:
                db.close()

            # Final receipt lands on PO-2026-2002 -> Online ACI MUST evaluate against FROZEN order-time bound (v1), NOT v2 rescore!
            rec_next = client.post(
                "/v1/receipts/record",
                headers=hdr,
                json={
                    "po_number": "PO-2026-2002",
                    "quantity_received": 100,
                    "actual_lead_days": 18.0,
                    "receipt_idempotency_key": "next-final-1",
                    "received_at": day13.isoformat(),
                },
            )
            assert rec_next.status_code == 200
            aci_upd = rec_next.json()["aci_update"]
            assert aci_upd["base_upper_pred"] == pytest.approx(frozen_raw_q90, abs=1e-3)
            assert aci_upd["bound_used"] == pytest.approx(frozen_bound, abs=1e-3)
    finally:
        app.dependency_overrides.clear()


# ── 4. CROSS-TENANT SANDBOX & IDEMPOTENCY ISOLATION ─────────────────────────


def test_two_tenants_identical_signal_id_isolated_zoho_sandbox_transfers_and_inventory(tmp_path):
    """Two tenants sending the exact same client signal idempotency_key to zoho_sandbox must create
    independent transfers with distinct external references, namespaced keys, and isolated inventory.
    """
    from api.main import get_zoho_sandbox_transport
    from api.services.connectors import reset_zoho_sandbox_transports
    from leadlock.connectors import ZohoInventoryConnector, ZohoSandboxMockTransport

    reset_zoho_sandbox_transports()
    engine = create_db_engine(f"sqlite:///{tmp_path}/sandbox_iso.db")
    init_db(engine)
    Session = sessionmaker(autocommit=False, autoflush=False, bind=engine, future=True)

    def _override():
        db = Session()
        try:
            yield db
        finally:
            db.close()

    def _setup_tenant(client: TestClient, email: str, ws_name: str, donor_stock: int) -> tuple[str, dict]:
        su = client.post(
            "/v1/auth/signup",
            json={"email": email, "password": "strongpassword123", "full_name": "Ops", "workspace_name": ws_name},
        )
        assert su.status_code == 201
        tid = su.json()["user"]["tenant_id"]
        hdr = {"Authorization": f"Bearer {su.json()['access_token']}"}
        assert client.post(
            "/v1/suppliers",
            headers=hdr,
            json={"supplier_code": "S-ISO", "name": "ISO Supplier", "country": "India", "quoted_lead_time_days": 8},
        ).status_code == 201
        assert client.post(
            "/v1/skus",
            headers=hdr,
            json={
                "sku": "DSP-042",
                "name": "OLED Display Module 6.1",
                "primary_supplier_code": "S-ISO",
                "current_stock": 20 + donor_stock,
                "reorder_point": 60,
                "unit_cost": 10.0,
                "stockout_cost_per_unit": 45.0,
                "daily_demand": 7.0,
                "warehouse_balances": {"WH-A-Chennai": 20, "WH-B-Pune": donor_stock},
                "backup_suppliers": [],
            },
        ).status_code == 201
        assert client.post(
            "/v1/orders",
            headers=hdr,
            json={
                "po_number": "PO-2026-5001",
                "sku": "DSP-042",
                "supplier_code": "S-ISO",
                "target_warehouse": "WH-A-Chennai",
                "quantity": 100,
                "unit_price": 10.0,
                "scheduled_days": 8,
                "eta_days_from_now": 4,
                "status": "in_transit",
            },
        ).status_code == 201
        return tid, hdr

    app.dependency_overrides[get_db] = _override
    try:
        with TestClient(app) as client:
            tid_a, hdr_a = _setup_tenant(client, "alpha@sandbox-iso.io", "Alpha Ops", donor_stock=120)
            tid_b, hdr_b = _setup_tenant(client, "beta@sandbox-iso.io", "Beta Ops", donor_stock=140)

            shared_signal_id = "client-sig-identical-999"
            email_payload = {
                "raw_text": "PO-2026-5001 is delayed by 5 days at customs. Price unchanged.",
                "idempotency_key": shared_signal_id,
                "connector": "zoho_sandbox",
                "prefer_llm": False,
            }

            res_a = client.post("/v1/signals/email", headers=hdr_a, json=email_payload)
            res_b = client.post("/v1/signals/email", headers=hdr_b, json=email_payload)
            assert res_a.status_code == 200, res_a.text
            assert res_b.status_code == 200, res_b.text

            body_a, body_b = res_a.json(), res_b.json()
            assert body_a["status"] == "auto_executed"
            assert body_b["status"] == "auto_executed"
            tr_qty_a = int(body_a["mitigation_plan"]["transfer_qty"])
            tr_qty_b = int(body_b["mitigation_plan"]["transfer_qty"])
            assert tr_qty_a > 0 and tr_qty_b > 0

            # External references must be distinct (no cross-tenant idempotency cache hit!)
            wb_a = body_a["erp_writebacks"][0]
            wb_b = body_b["erp_writebacks"][0]
            assert wb_a["ok"] is True and wb_b["ok"] is True
            assert wb_a["external_reference_id"] != wb_b["external_reference_id"]
            assert wb_a["external_reference_id"].startswith("ZOHO-TO-")
            assert wb_b["external_reference_id"].startswith("ZOHO-TO-")

            # Sandbox transports are strictly separate per tenant
            t_a = get_zoho_sandbox_transport(tid_a)
            t_b = get_zoho_sandbox_transport(tid_b)
            assert t_a is not t_b
            assert len(t_a.transfer_orders) == 1
            assert len(t_b.transfer_orders) == 1
            assert t_a.transfer_orders[0]["transfer_order_id"] == wb_a["external_reference_id"]
            assert t_b.transfer_orders[0]["transfer_order_id"] == wb_b["external_reference_id"]
            assert t_a.transfer_orders[0]["organization_id"] == f"sandbox-{tid_a}"
            assert t_b.transfer_orders[0]["organization_id"] == f"sandbox-{tid_b}"

            # Outbound X-Idempotency-Key headers must be namespaced by tenant + action
            req_key_a = next(r["idempotency_key"] for r in t_a.request_log if r["method"] == "POST")
            req_key_b = next(r["idempotency_key"] for r in t_b.request_log if r["method"] == "POST")
            assert req_key_a != req_key_b
            assert tid_a in req_key_a and "warehouse_transfer" in req_key_a
            assert tid_b in req_key_b and "warehouse_transfer" in req_key_b

            # Local mirror warehouse balances & sandbox mock inventory are independently mutated per tenant
            sku_a = client.get("/v1/skus", headers=hdr_a).json()["skus"][0]["warehouse_balances"]
            sku_b = client.get("/v1/skus", headers=hdr_b).json()["skus"][0]["warehouse_balances"]
            assert sku_a == {"WH-A-Chennai": 20 + tr_qty_a, "WH-B-Pune": 120 - tr_qty_a}
            assert sku_b == {"WH-A-Chennai": 20 + tr_qty_b, "WH-B-Pune": 140 - tr_qty_b}

            mock_wh_a = {w["warehouse_name"]: w["warehouse_stock_on_hand"] for w in t_a.items[0]["warehouses"]}
            mock_wh_b = {w["warehouse_name"]: w["warehouse_stock_on_hand"] for w in t_b.items[0]["warehouses"]}
            assert mock_wh_a == {"WH-A-Chennai": 45 + tr_qty_a, "WH-B-Pune": 65 - tr_qty_a}
            assert mock_wh_b == {"WH-A-Chennai": 45 + tr_qty_b, "WH-B-Pune": 65 - tr_qty_b}

        # Direct transport unit check: even if two orgs share a ZohoSandboxMockTransport with the same raw key,
        # namespaced caching produces distinct transfer references while same-tenant retries still deduplicate.
        async def _check_direct_namespacing():
            shared_transport = ZohoSandboxMockTransport()
            c1 = ZohoInventoryConnector(organization_id="org-1", tenant_id="t1", transport=shared_transport)
            c2 = ZohoInventoryConnector(organization_id="org-2", tenant_id="t2", transport=shared_transport)
            r1 = await c1.create_warehouse_transfer("DSP-042", "WH-B-Pune", "WH-A-Chennai", 5, "same-raw-key")
            r1_dup = await c1.create_warehouse_transfer("DSP-042", "WH-B-Pune", "WH-A-Chennai", 5, "same-raw-key")
            r2 = await c2.create_warehouse_transfer("DSP-042", "WH-B-Pune", "WH-A-Chennai", 5, "same-raw-key")
            assert r1.external_reference_id == r1_dup.external_reference_id
            assert r1.external_reference_id != r2.external_reference_id
            assert len(shared_transport.transfer_orders) == 2

        asyncio.run(_check_direct_namespacing())
    finally:
        app.dependency_overrides.clear()
        reset_zoho_sandbox_transports()

