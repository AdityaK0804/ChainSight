"""Step B Tests: Multi-Tenant Auth, Dynamic.xyz RS256 JWKS, API Keys, RBAC, Full CRUD, & Proposal Rollback."""

from __future__ import annotations

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from api.auth import _get_or_provision_dynamic_user, verify_dynamic_jwt
from api.database import create_db_engine, get_db, init_db
from api.main import app


@pytest.fixture()
def isolated_client(tmp_path):
    engine = create_db_engine(f"sqlite:///{tmp_path}/step_b.db")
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


def _signup(client: TestClient, email: str, workspace: str) -> dict:
    r = client.post(
        "/v1/auth/signup",
        json={"email": email, "password": "strongpassword123", "full_name": "Admin User", "workspace_name": workspace},
    )
    assert r.status_code == 201, r.text
    return r.json()


def test_unauthenticated_requests_rejected(isolated_client):
    client, _ = isolated_client
    assert client.get("/v1/dashboard/summary").status_code == 401
    assert client.get("/v1/suppliers").status_code == 401
    assert client.post("/v1/signals/email", json={"raw_text": "PO-1 delayed 5 days"}).status_code == 401


def test_strict_cross_tenant_isolation_and_rbac(isolated_client):
    client, _ = isolated_client

    # Tenant A (Owner) + Buyer + Viewer
    owner_a = _signup(client, "owner@alpha.io", "Alpha Mfg")
    hdr_owner_a = {"Authorization": f"Bearer {owner_a['access_token']}"}
    assert client.post("/v1/demo/seed", headers=hdr_owner_a).status_code == 200

    # Add Buyer & Viewer to Alpha Mfg
    assert client.post(
        "/v1/auth/members",
        headers=hdr_owner_a,
        json={"email": "buyer@alpha.io", "password": "buyerpassword123", "full_name": "Buyer A", "role": "buyer"},
    ).status_code == 201
    assert client.post(
        "/v1/auth/members",
        headers=hdr_owner_a,
        json={"email": "viewer@alpha.io", "password": "viewerpassword123", "full_name": "Viewer A", "role": "viewer"},
    ).status_code == 201

    buyer_tok = client.post("/v1/auth/login", json={"email": "buyer@alpha.io", "password": "buyerpassword123"}).json()["access_token"]
    viewer_tok = client.post("/v1/auth/login", json={"email": "viewer@alpha.io", "password": "viewerpassword123"}).json()["access_token"]
    hdr_buyer = {"Authorization": f"Bearer {buyer_tok}"}
    hdr_viewer = {"Authorization": f"Bearer {viewer_tok}"}

    # RBAC checks:
    # 1. Viewer can read dashboard & suppliers, CANNOT ingest email or update policy
    assert client.get("/v1/dashboard/summary", headers=hdr_viewer).status_code == 200
    assert client.post("/v1/signals/email", headers=hdr_viewer, json={"raw_text": "PO-2026-0891 delayed 5 days"}).status_code == 403
    assert client.put("/v1/policy", headers=hdr_viewer, json={"budget_cap_usd": 9000}).status_code == 403

    # 2. Buyer CAN ingest email, CANNOT change autonomy policy or mint API keys
    ing = client.post(
        "/v1/signals/email",
        headers=hdr_buyer,
        json={"raw_text": "PO-2026-0891 delayed 10 days, unit price up $2.00.", "prefer_llm": False},
    )
    assert ing.status_code == 200
    pid = ing.json()["proposal_id"]
    assert client.put("/v1/policy", headers=hdr_buyer, json={"budget_cap_usd": 9000}).status_code == 403
    assert client.post("/v1/auth/api-keys", headers=hdr_buyer, json={"name": "hack", "role": "owner"}).status_code == 403

    # 3. Owner CAN update policy
    assert client.put("/v1/policy", headers=hdr_owner_a, json={"budget_cap_usd": 7500}).status_code == 200

    # 4. Cross-Tenant Isolation: Tenant B CANNOT see or approve Tenant A's proposal or SKUs!
    owner_b = _signup(client, "owner@beta.io", "Beta Corp")
    hdr_owner_b = {"Authorization": f"Bearer {owner_b['access_token']}"}
    assert client.get("/v1/skus", headers=hdr_owner_b).json()["count"] == 0
    assert client.post(f"/v1/proposals/{pid}/decide", headers=hdr_owner_b, json={"decision": "approved"}).status_code == 404


def test_scoped_api_key_lifecycle_and_revocation(isolated_client):
    client, _ = isolated_client
    owner = _signup(client, "keys@alpha.io", "KeyCorp")
    hdr_owner = {"Authorization": f"Bearer {owner['access_token']}"}

    created = client.post("/v1/auth/api-keys", headers=hdr_owner, json={"name": "Zoho Sync Key", "role": "buyer"})
    assert created.status_code == 201
    raw_key = created.json()["api_key"]
    key_id = created.json()["id"]
    assert raw_key.startswith("ll_live_")

    # API key authenticates cleanly as buyer
    me = client.get("/v1/auth/me", headers={"X-API-Key": raw_key})
    assert me.status_code == 200
    assert me.json()["auth_method"] == "api_key"
    assert me.json()["role"] == "buyer"

    # Buyer-scoped API key cannot modify owner-only policy
    assert client.put("/v1/policy", headers={"X-API-Key": raw_key}, json={"budget_cap_usd": 9999}).status_code == 403

    # Revoke key -> immediately fails with 401
    assert client.delete(f"/v1/auth/api-keys/{key_id}", headers=hdr_owner).status_code == 200
    assert client.get("/v1/auth/me", headers={"X-API-Key": raw_key}).status_code == 401


def test_dynamic_xyz_rs256_jwt_verification_and_auto_workspace_provisioning(isolated_client):
    _, Session = isolated_client
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_pem = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("utf-8")

    # Simulate a Dynamic.xyz Google OAuth RS256 token
    token = jwt.encode(
        {"sub": "dyn-user-991", "email": "founder@google-login.io", "given_name": "Aditya"},
        private_key,
        algorithm="RS256",
    )
    claims = verify_dynamic_jwt(token, public_key_override=public_pem)
    assert claims["email"] == "founder@google-login.io"

    db = Session()
    try:
        user1 = _get_or_provision_dynamic_user(db, claims)
        user2 = _get_or_provision_dynamic_user(db, claims)
        assert user1.id == user2.id
        assert user1.role == "owner"
        assert user1.external_provider == "dynamic_xyz"
    finally:
        db.close()


def test_dynamic_login_blocks_unverified_password_pre_account_takeover(isolated_client, monkeypatch):
    """An unverified password signup must NEVER be auto-linked to or retain access to a social-login workspace."""
    from fastapi import HTTPException

    import api.auth as auth_mod
    import api.routers.auth as auth_router_mod
    from api.models import UserAccountRecord

    client, Session = isolated_client
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_pem = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("utf-8")

    monkeypatch.setattr(auth_mod, "get_dynamic_jwks_url", lambda: "https://mock.dynamic.local/jwks")
    monkeypatch.setattr(
        auth_mod,
        "verify_dynamic_jwt",
        lambda tok, **kw: verify_dynamic_jwt(tok, public_key_override=public_pem),
    )
    monkeypatch.setattr(
        auth_router_mod,
        "verify_dynamic_jwt",
        lambda tok, **kw: verify_dynamic_jwt(tok, public_key_override=public_pem),
    )

    # 1. Attacker pre-registers victim's email with an unverified password account
    attacker = _signup(client, "victim@acme-ops.io", "Attacker Trap Workspace")
    attacker_hdr = {"Authorization": f"Bearer {attacker['access_token']}"}
    attacker_tid = attacker["user"]["tenant_id"]

    # 2. Victim signs in via Google / Dynamic.xyz with verified subject + email
    victim_dynamic_jwt = jwt.encode(
        {
            "sub": "dyn-google-victim-42",
            "email": "victim@acme-ops.io",
            "email_verified": True,
            "given_name": "Real Victim",
        },
        private_key,
        algorithm="RS256",
    )
    victim_hdr = {"Authorization": f"Bearer {victim_dynamic_jwt}"}

    # Must REJECT with 409 Conflict instead of silently linking victim into attacker's workspace!
    res_me = client.get("/v1/auth/me", headers=victim_hdr)
    assert res_me.status_code == 409, res_me.text

    # Direct helper call must also reject with 409 and leave attacker's row unlinked
    db = Session()
    try:
        with pytest.raises(HTTPException) as exc_info:
            _get_or_provision_dynamic_user(
                db,
                {"sub": "dyn-google-victim-42", "email": "victim@acme-ops.io", "email_verified": True},
            )
        assert exc_info.value.status_code == 409
        attacker_row = db.query(UserAccountRecord).filter_by(email="victim@acme-ops.io").first()
        assert attacker_row is not None
        assert attacker_row.external_sub is None
        assert attacker_row.external_provider is None
        assert attacker_row.email_verified is False
    finally:
        db.close()

    # 3. Unverified password account CANNOT call explicit /v1/auth/link-dynamic either (403)
    res_link_unverified = client.post(
        "/v1/auth/link-dynamic",
        headers=attacker_hdr,
        json={"dynamic_token": victim_dynamic_jwt},
    )
    assert res_link_unverified.status_code == 403, res_link_unverified.text

    # 4. Reverse direction: social-login user provisions workspace first; password signup cannot hijack it
    social_jwt = jwt.encode(
        {
            "sub": "dyn-google-founder-99",
            "email": "social-owner@acme-ops.io",
            "email_verified": True,
            "given_name": "Social Owner",
        },
        private_key,
        algorithm="RS256",
    )
    social_me = client.get("/v1/auth/me", headers={"Authorization": f"Bearer {social_jwt}"})
    assert social_me.status_code == 200, social_me.text
    social_tid = social_me.json()["tenant_id"]
    assert social_tid != attacker_tid

    # Unverified signup with same email is rejected (409), and password login is rejected (401)
    dup_signup = client.post(
        "/v1/auth/signup",
        json={
            "email": "social-owner@acme-ops.io",
            "password": "attackerpassword99",
            "full_name": "Attacker",
            "workspace_name": "Hijack",
        },
    )
    assert dup_signup.status_code == 409
    bad_login = client.post(
        "/v1/auth/login",
        json={"email": "social-owner@acme-ops.io", "password": "attackerpassword99"},
    )
    assert bad_login.status_code == 401

    # Different Dynamic subject claiming the same email is ALSO rejected (409)
    spoof_sub_jwt = jwt.encode(
        {"sub": "dyn-other-sub-999", "email": "social-owner@acme-ops.io", "email_verified": True},
        private_key,
        algorithm="RS256",
    )
    assert client.get("/v1/auth/me", headers={"Authorization": f"Bearer {spoof_sub_jwt}"}).status_code == 409

    # 5. Explicit authenticated linking succeeds ONLY after the password account's email is verified
    db = Session()
    try:
        verified_row = db.query(UserAccountRecord).filter_by(email="victim@acme-ops.io").first()
        verified_row.email_verified = True
        db.commit()
    finally:
        db.close()

    res_link_ok = client.post(
        "/v1/auth/link-dynamic",
        headers=attacker_hdr,
        json={"dynamic_token": victim_dynamic_jwt},
    )
    assert res_link_ok.status_code == 200, res_link_ok.text
    assert res_link_ok.json()["external_sub"] == "dyn-google-victim-42"

    # Now Dynamic login resolves cleanly by (external_provider, external_sub)
    res_me_linked = client.get("/v1/auth/me", headers=victim_hdr)
    assert res_me_linked.status_code == 200
    assert res_me_linked.json()["tenant_id"] == attacker_tid


def test_full_frontend_crud_and_tier0_proposal_rollback(isolated_client):
    client, _ = isolated_client
    owner = _signup(client, "crud@acme.io", "Acme Ops")
    hdr = {"Authorization": f"Bearer {owner['access_token']}"}

    # Create Supplier
    sup = client.post(
        "/v1/suppliers",
        headers=hdr,
        json={"supplier_code": "S-1", "name": "Mumbai Bolts", "country": "India", "quoted_lead_time_days": 8},
    )
    assert sup.status_code == 201

    # Reject invalid SKU where warehouse balances exceed total stock
    bad_sku = client.post(
        "/v1/skus",
        headers=hdr,
        json={
            "sku": "BLT-10",
            "name": "Steel Bolt",
            "primary_supplier_code": "S-1",
            "current_stock": 50,
            "warehouse_balances": {"WH-A": 40, "WH-B": 40},
        },
    )
    assert bad_sku.status_code == 400

    # Create valid SKU (no backup supplier -> forces pure reversible warehouse transfer!)
    ok_sku = client.post(
        "/v1/skus",
        headers=hdr,
        json={
            "sku": "BLT-10",
            "name": "Steel Bolt",
            "primary_supplier_code": "S-1",
            "current_stock": 140,
            "reorder_point": 60,
            "unit_cost": 10.0,
            "stockout_cost_per_unit": 45.0,
            "daily_demand": 7.0,
            "warehouse_balances": {"WH-A": 20, "WH-B": 120},
            "backup_suppliers": [],
        },
    )
    assert ok_sku.status_code == 201

    # Create Open PO
    po = client.post(
        "/v1/orders",
        headers=hdr,
        json={
            "po_number": "PO-2026-1001",
            "sku": "BLT-10",
            "supplier_code": "S-1",
            "target_warehouse": "WH-A",
            "quantity": 100,
            "unit_price": 10.0,
            "scheduled_days": 8,
            "eta_days_from_now": 4,
            "status": "in_transit",
        },
    )
    assert po.status_code == 201

    # Clean high-confidence delay email -> Tier-0 Auto-Executes reversible WH-B -> WH-A transfer!
    res = client.post(
        "/v1/signals/email",
        headers=hdr,
        json={"raw_text": "PO-2026-1001 delayed 6 days due to port congestion.", "prefer_llm": False},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["mitigation_plan"]["transfer_qty"] > 0
    assert body["policy_verdict"]["auto_execute_transfer"] is True
    pid = body["proposal_id"]
    moved = body["mitigation_plan"]["transfer_qty"]

    # Check warehouse balance moved atomically
    skus_after = client.get("/v1/skus", headers=hdr).json()["skus"][0]["warehouse_balances"]
    assert skus_after["WH-A"] == 20 + moved
    assert skus_after["WH-B"] == 120 - moved

    # Rollback the auto-executed transfer -> balances restored cleanly!
    rb = client.post(f"/v1/proposals/{pid}/rollback", headers=hdr)
    assert rb.status_code == 200
    assert rb.json()["status"] == "rolled_back"
    skus_restored = client.get("/v1/skus", headers=hdr).json()["skus"][0]["warehouse_balances"]
    assert skus_restored["WH-A"] == 20
    assert skus_restored["WH-B"] == 120

    # Dashboard summary reflects live workspace KPIs
    dash = client.get("/v1/dashboard/summary", headers=hdr)
    assert dash.status_code == 200
    assert dash.json()["kpis"]["total_skus"] == 1
    assert dash.json()["kpis"]["open_pos"] == 1
