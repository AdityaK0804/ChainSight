"""Live End-to-End Product Walkthrough for Leadlock.

Runs a realistic multi-warehouse electronics ops scenario against the FastAPI app
and prints every step (Auth -> Seed -> Messy Supplier Email -> Conformal ML ->
MILP + Rust Self-Healing Critic -> Policy Gate -> 1-Click Approve -> HMAC ERP Receipt Webhook -> RL Close).

Usage:
    .venv/bin/python scripts/live_demo_trace.py
"""

from __future__ import annotations

import hashlib
import hmac
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from api.database import create_db_engine, get_db, init_db
from api.main import app


def run_trace() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        eng = create_db_engine(f"sqlite:///{tmp}/demo_trace.db")
        init_db(eng)
        Session = sessionmaker(autocommit=False, autoflush=False, bind=eng, future=True)

        def _override():
            db = Session()
            try:
                yield db
            finally:
                db.close()

        app.dependency_overrides[get_db] = _override
        try:
            with TestClient(app) as client:
                print("\n=== 1. WORKSPACE SIGNUP & DEMO SEED ===")
                su = client.post(
                    "/v1/auth/signup",
                    json={
                        "email": "ops@chennai-electronics.io",
                        "password": "leadlockpassword123",
                        "full_name": "Aditya Kumar",
                        "workspace_name": "Chennai Electronics Pvt Ltd",
                    },
                ).json()
                hdr = {"Authorization": f"Bearer {su['access_token']}"}
                tid = su["user"]["tenant_id"]
                print(f"Created workspace: {su['user']['workspace_name']} ({tid}) | Role: {su['user']['role']}")
                client.post("/v1/demo/seed", headers=hdr)

                print("\n=== 2. CONFIGURE ZOHO CONNECTOR & WEBHOOK SECRET ===")
                secret = "zoho-hmac-live-secret-2026"
                cfg = client.put(
                    "/v1/connectors/config",
                    headers=hdr,
                    json={
                        "connector_type": "zoho_inventory",
                        "zoho_org_id": "ORG-88412",
                        "zoho_access_token": "zoho-oauth-token-demo",
                        "webhook_signing_secret": secret,
                        "is_live_mode": False,
                    },
                ).json()
                print(f"Configured connector: {cfg['connector_type']} | Webhook path: {cfg['inbound_webhook_path']}")

                print("\n=== 3. MESSY SUPPLIER EMAIL HITS INBOX ===")
                email_text = (
                    "Hi Aditya, sorry — container stuck at Nhava Sheva on PO-2026-0891. "
                    "Shipping 40 pcs Friday, remaining 60 delayed 12 days, unit price up from $28.50 to $30.50."
                )
                print(f"Inbound email: {email_text}")
                res = client.post(
                    "/v1/signals/email",
                    headers=hdr,
                    json={
                        "sender_email": "dispatch@shenzhen-elec.example",
                        "raw_text": email_text,
                        "connector": "zoho_sandbox",
                        "prefer_llm": False,
                    },
                ).json()

                p = res["parsed"]
                f = res["conformal_forecast"]
                m = res["mitigation_plan"]
                v = res["policy_verdict"]
                print(f"Parsed JSON   : PO={p['po_number']} | event={p['event_type']} | partial={p['partial_shipped_qty']} | "
                      f"rem={p['delayed_remaining_qty']} | slip=+{p['eta_slip_days']}d | price_delta=+${p['unit_price_delta']} | conf={p['extraction_confidence']}")
                print(f"Conformal ML  : P50=+{f['p50_delay_days']}d | P90_Conformal_Upper=+{f['p90_upper_conformal_days']}d | "
                      f"late_prob={f['late_probability']} | alpha_t={f['alpha_t']}")
                print(f"MILP + Critic : engine={m['simulation_engine']} | iterations={m['critic_iterations']} | self_healed={m['critic_self_healed']} | "
                      f"solve_verify={m['solve_and_verify_ms']}ms | violations={len(m['constraint_violations'])}")
                print(f"Verified Plan : transfer={m['transfer_qty']} units | split_po={m['split_qty']} units | expedite={m['expedite']} | "
                      f"cost=${m['direct_action_cost_usd']} vs do_nothing=${m['do_nothing_cost_usd']} -> SAVES ${m['expected_savings_usd']}")
                print(f"Policy Gate   : tier={v['tier']} | auto_transfer={v['auto_execute_transfer']} | reasons={v['reasons']}")
                if res["erp_writebacks"]:
                    wb = res["erp_writebacks"][0]
                    print(f"Auto Writeback: {wb['endpoint']} -> ref={wb['external_reference_id']} (ok={wb['ok']})")

                print("\n=== 4. BUYER 1-CLICK APPROVE -> ZOHO SPLIT PO ===")
                dec = client.post(
                    f"/v1/proposals/{res['proposal_id']}/decide",
                    headers=hdr,
                    json={"decision": "approved", "connector": "zoho_sandbox"},
                ).json()
                print(f"Proposal #{dec['proposal_id']} status={dec['status']} | total ERP writebacks={len(dec['erp_writebacks'])}")

                print("\n=== 5. HMAC-SIGNED ERP RECEIPT WEBHOOK -> CLOSES RL & CUSUM ===")
                wh_payload = {
                    "event_type": "purchase_receive",
                    "data": {
                        "po_number": "PO-2026-0891",
                        "quantity_received": 100,
                        "actual_lead_days": 22.0,
                        "realized_stockout_cost_usd": 95.0,
                    },
                }
                raw = json.dumps(wh_payload).encode("utf-8")
                sig = hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
                wh_res = client.post(
                    cfg["inbound_webhook_path"],
                    content=raw,
                    headers={"Content-Type": "application/json", "X-Leadlock-Signature": sig, "X-Idempotency-Key": "demo-wh-1"},
                ).json()
                print(f"ERP Webhook   : {wh_res['result']}")

                dash = client.get("/v1/dashboard/summary", headers=hdr).json()
                print("\n=== 6. LIVE DASHBOARD SUMMARY ===")
                print(json.dumps(dash["kpis"], indent=2))
                print("Bandit RL State:", dash["bandit_rl"])
        finally:
            app.dependency_overrides.clear()


if __name__ == "__main__":
    run_trace()
