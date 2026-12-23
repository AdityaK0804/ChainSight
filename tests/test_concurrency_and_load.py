"""Step D Tests: Atomic Double-Approve Concurrency Race & 5,000-Row Bulk CSV Load Benchmark."""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from api.database import create_db_engine, get_db, init_db
from api.main import app, get_zoho_sandbox_transport


def test_concurrent_double_approve_creates_only_one_zoho_po(tmp_path):
    """8 simultaneous buyers clicking Approve on the exact same millisecond must create ONLY 1 backup PO."""
    engine = create_db_engine(f"sqlite:///{tmp_path}/race.db")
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
                    "email": "race@leadlock.io",
                    "password": "strongpassword123",
                    "full_name": "Race Owner",
                    "workspace_name": "RaceCorp",
                },
            )
            assert su.status_code == 201
            tid = su.json()["user"]["tenant_id"]
            hdr = {"Authorization": f"Bearer {su.json()['access_token']}"}
            assert client.post("/v1/demo/seed", headers=hdr).status_code == 200

            ing = client.post(
                "/v1/signals/email",
                headers=hdr,
                json={
                    "raw_text": "PO-2026-0891 stuck at port: shipping 40 pcs Friday, remaining 60 delayed 12 days, price from $28.50 to $30.50.",
                    "connector": "zoho_sandbox",
                    "prefer_llm": False,
                },
            )
            assert ing.status_code == 200
            pid = ing.json()["proposal_id"]

            zoho_sandbox = get_zoho_sandbox_transport(tid)
            pos_before = len(zoho_sandbox.purchase_orders)
            n_threads = 8
            barrier = threading.Barrier(n_threads)

            def _approve_once(_):
                barrier.wait()
                with TestClient(app) as local_client:
                    r = local_client.post(
                        f"/v1/proposals/{pid}/decide",
                        headers=hdr,
                        json={"decision": "approved", "connector": "zoho_sandbox"},
                    )
                    return r.status_code, r.json()

            with ThreadPoolExecutor(max_workers=n_threads) as pool:
                outcomes = list(pool.map(_approve_once, range(n_threads)))

            assert all(code == 200 for code, _ in outcomes)
            winners = [body for _, body in outcomes if not body.get("idempotent_replay")]
            replays = [body for _, body in outcomes if body.get("idempotent_replay")]
            assert len(winners) == 1
            assert len(replays) == n_threads - 1
            # Strictly at most 1 new Zoho PO created across all 8 concurrent callers!
            assert len(zoho_sandbox.purchase_orders) <= pos_before + 1
    finally:
        app.dependency_overrides.clear()


def test_5000_row_bulk_csv_sync_performance(tmp_path):
    """Verify 5,000-row bulk CSV import (zero + non-zero rows unified) completes cleanly under 3 seconds."""
    engine = create_db_engine(f"sqlite:///{tmp_path}/bulk.db")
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
                    "email": "bulk@leadlock.io",
                    "password": "strongpassword123",
                    "full_name": "Bulk Owner",
                    "workspace_name": "BulkCorp",
                },
            )
            hdr = {"Authorization": f"Bearer {su.json()['access_token']}"}

            lines = ["sku,name,current_stock,unit_cost,daily_demand,reorder_point"]
            for i in range(5000):
                stock = 0 if i % 10 == 0 else (i % 500) + 1
                lines.append(f"SKU-{i:05d},Component {i},{stock},{10.0 + (i % 50):.2f},5.0,50")
            csv_text = "\n".join(lines)

            t0 = time.perf_counter()
            res = client.post("/v1/connectors/sync/csv", headers=hdr, json={"csv_text": csv_text})
            elapsed = time.perf_counter() - t0
            assert res.status_code == 200, res.text
            assert res.json()["synced_skus"] == 5000
            assert elapsed < 3.0, f"5,000-row CSV sync took too long: {elapsed:.2f}s"
    finally:
        app.dependency_overrides.clear()
