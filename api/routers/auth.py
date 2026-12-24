"""System health, authentication, workspace members, and scoped tenant API keys router."""

from __future__ import annotations

import threading
import time
import uuid
from collections import defaultdict, deque
from typing import Deque, Dict

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from leadlock.optimizer import RUST_KERNEL_AVAILABLE

from ..auth import (
    AuthContext,
    generate_api_key,
    get_auth_context,
    get_dynamic_jwks_url,
    hash_password,
    issue_access_token,
    link_dynamic_identity_to_user,
    require_roles,
    verify_dynamic_jwt,
    verify_password,
)
from ..database import get_db
from ..models import TenantAPIKeyRecord, UserAccountRecord, WorkspaceRecord
from ..schemas import (
    AddMemberRequest,
    CreateAPIKeyRequest,
    LinkDynamicAccountRequest,
    LoginRequest,
    SignupRequest,
)
from ..services.forecasting import get_forecaster
from ..services.health import get_or_create_policy

router = APIRouter()

LOGIN_RATE_LIMIT_MAX_FAILURES = 5
LOGIN_RATE_LIMIT_WINDOW_SECONDS = 60.0
_LOGIN_RL_LOCK = threading.Lock()
_LOGIN_FAILURES: Dict[str, Deque[float]] = defaultdict(deque)


def reset_login_rate_limiter() -> None:
    """Clear in-memory failed-login counters (for test isolation)."""
    with _LOGIN_RL_LOCK:
        _LOGIN_FAILURES.clear()


def _prune_and_check_login_rate_limit(key: str, now_mono: float) -> None:
    with _LOGIN_RL_LOCK:
        bucket = _LOGIN_FAILURES[key]
        cutoff = now_mono - LOGIN_RATE_LIMIT_WINDOW_SECONDS
        while bucket and bucket[0] < cutoff:
            bucket.popleft()
        if len(bucket) >= LOGIN_RATE_LIMIT_MAX_FAILURES:
            retry_after = max(1, int(LOGIN_RATE_LIMIT_WINDOW_SECONDS - (now_mono - bucket[0])))
            raise HTTPException(
                status_code=429,
                detail="Too many failed login attempts. Try again shortly.",
                headers={"Retry-After": str(retry_after)},
            )


def _record_login_failure(key: str, now_mono: float) -> None:
    with _LOGIN_RL_LOCK:
        bucket = _LOGIN_FAILURES[key]
        bucket.append(now_mono)


def _clear_login_failures(key: str) -> None:
    with _LOGIN_RL_LOCK:
        _LOGIN_FAILURES.pop(key, None)


@router.get("/health", tags=["System"])
def health(db: Session = Depends(get_db)):
    forecaster = get_forecaster()
    return {
        "status": "ready",
        "service": "leadlock-api",
        "version": "0.3.0",
        "rust_pyo3_kernel": RUST_KERNEL_AVAILABLE,
        "dataco_model_loaded": forecaster is not None,
        "model_version": forecaster.model_version if forecaster else "",
        "feature_schema_version": forecaster.encoder.schema_version if (forecaster and forecaster.encoder) else "",
        "dynamic_xyz_configured": get_dynamic_jwks_url() is not None,
        "db_connected": db.bind is not None,
    }


@router.post("/v1/auth/signup", status_code=201, tags=["Auth & Team"])
def signup(req: SignupRequest, db: Session = Depends(get_db)):
    email = req.email.strip().lower()
    if db.query(UserAccountRecord).filter_by(email=email).first():
        raise HTTPException(status_code=409, detail="Email already registered.")

    tenant_id = f"ws-{uuid.uuid4().hex[:10]}"
    ws = WorkspaceRecord(tenant_id=tenant_id, name=req.workspace_name.strip())
    user = UserAccountRecord(
        email=email,
        full_name=req.full_name.strip(),
        password_hash=hash_password(req.password),
        email_verified=False,
        tenant_id=tenant_id,
        role="owner",
    )
    db.add(ws)
    db.add(user)
    db.commit()
    db.refresh(user)
    get_or_create_policy(db, tenant_id)

    return {
        "access_token": issue_access_token(user),
        "token_type": "bearer",
        "user": {
            "id": user.id,
            "email": user.email,
            "full_name": user.full_name,
            "tenant_id": user.tenant_id,
            "workspace_name": ws.name,
            "role": user.role,
        },
    }


@router.post("/v1/auth/login", tags=["Auth & Team"])
def login(req: LoginRequest, request: Request, db: Session = Depends(get_db)):
    email = req.email.strip().lower()
    client_ip = request.client.host if request.client else "unknown"
    rl_key = f"{email}|{client_ip}"
    now_mono = time.monotonic()
    _prune_and_check_login_rate_limit(rl_key, now_mono)

    user = db.query(UserAccountRecord).filter_by(email=email, is_active=True).first()
    if not user or not user.password_hash or not verify_password(req.password, user.password_hash):
        _record_login_failure(rl_key, now_mono)
        raise HTTPException(status_code=401, detail="Invalid email or password.")

    _clear_login_failures(rl_key)
    ws = db.query(WorkspaceRecord).filter_by(tenant_id=user.tenant_id).first()
    return {
        "access_token": issue_access_token(user),
        "token_type": "bearer",
        "user": {
            "id": user.id,
            "email": user.email,
            "full_name": user.full_name,
            "tenant_id": user.tenant_id,
            "workspace_name": ws.name if ws else user.tenant_id,
            "role": user.role,
        },
    }


@router.get("/v1/auth/me", tags=["Auth & Team"])
def auth_me(auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)):
    ws = db.query(WorkspaceRecord).filter_by(tenant_id=auth.tenant_id).first()
    return {
        "tenant_id": auth.tenant_id,
        "workspace_name": ws.name if ws else auth.tenant_id,
        "email": auth.email,
        "role": auth.role,
        "auth_method": auth.auth_method,
    }


@router.post("/v1/auth/link-dynamic", tags=["Auth & Team"])
def link_dynamic_account(
    req: LinkDynamicAccountRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    """Explicitly link a verified Dynamic.xyz identity onto an authenticated, email-verified user."""
    if auth.user_id is None:
        raise HTTPException(status_code=403, detail="API keys cannot link external user identities.")
    user = db.query(UserAccountRecord).filter_by(id=auth.user_id, is_active=True).first()
    if not user:
        raise HTTPException(status_code=401, detail="Account not found.")
    try:
        claims = verify_dynamic_jwt(req.dynamic_token)
    except Exception as exc:
        raise HTTPException(status_code=401, detail=f"Invalid Dynamic.xyz JWT: {exc}")
    linked = link_dynamic_identity_to_user(db, user, claims)
    return {
        "linked": True,
        "user_id": linked.id,
        "tenant_id": linked.tenant_id,
        "external_provider": linked.external_provider,
        "external_sub": linked.external_sub,
    }


@router.post("/v1/auth/members", status_code=201, tags=["Auth & Team"])
def add_workspace_member(
    req: AddMemberRequest,
    auth: AuthContext = Depends(require_roles("owner")),
    db: Session = Depends(get_db),
):
    email = req.email.strip().lower()
    if db.query(UserAccountRecord).filter_by(email=email).first():
        raise HTTPException(status_code=409, detail="Email already registered.")
    member = UserAccountRecord(
        email=email,
        full_name=req.full_name.strip(),
        password_hash=hash_password(req.password),
        tenant_id=auth.tenant_id,
        role=req.role,
    )
    db.add(member)
    db.commit()
    db.refresh(member)
    return {"id": member.id, "email": member.email, "role": member.role, "tenant_id": member.tenant_id}


@router.get("/v1/auth/members", tags=["Auth & Team"])
def list_workspace_members(
    auth: AuthContext = Depends(require_roles("owner")),
    db: Session = Depends(get_db),
):
    rows = db.query(UserAccountRecord).filter_by(tenant_id=auth.tenant_id, is_active=True).all()
    return {
        "count": len(rows),
        "members": [{"id": u.id, "email": u.email, "full_name": u.full_name, "role": u.role} for u in rows],
    }


@router.delete("/v1/auth/members/{member_id}", tags=["Auth & Team"])
def remove_workspace_member(
    member_id: int,
    auth: AuthContext = Depends(require_roles("owner")),
    db: Session = Depends(get_db),
):
    """Deactivate and remove a workspace member (cannot remove self or last active owner)."""
    target = db.query(UserAccountRecord).filter_by(id=member_id, tenant_id=auth.tenant_id, is_active=True).first()
    if not target:
        raise HTTPException(status_code=404, detail="Workspace member not found.")
    if auth.user_id is not None and target.id == auth.user_id:
        raise HTTPException(status_code=400, detail="Owners cannot remove themselves.")
    if target.role == "owner":
        other_owners = (
            db.query(UserAccountRecord)
            .filter(
                UserAccountRecord.tenant_id == auth.tenant_id,
                UserAccountRecord.role == "owner",
                UserAccountRecord.is_active.is_(True),
                UserAccountRecord.id != target.id,
            )
            .count()
        )
        if other_owners == 0:
            raise HTTPException(status_code=400, detail="Cannot remove the last active workspace owner.")
    target.is_active = False
    db.commit()
    return {"removed": True, "id": target.id, "email": target.email}


@router.post("/v1/auth/api-keys", status_code=201, tags=["Auth & Team"])
def create_api_key(
    req: CreateAPIKeyRequest,
    auth: AuthContext = Depends(require_roles("owner")),
    db: Session = Depends(get_db),
):
    plaintext, prefix, digest = generate_api_key()
    row = TenantAPIKeyRecord(
        tenant_id=auth.tenant_id,
        name=req.name.strip(),
        key_prefix=prefix,
        key_hash=digest,
        role=req.role,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return {
        "id": row.id,
        "name": row.name,
        "role": row.role,
        "key_prefix": row.key_prefix,
        "api_key": plaintext,
        "notice": "Save this API key now — it will never be shown again.",
    }


@router.get("/v1/auth/api-keys", tags=["Auth & Team"])
def list_api_keys(
    auth: AuthContext = Depends(require_roles("owner")),
    db: Session = Depends(get_db),
):
    rows = db.query(TenantAPIKeyRecord).filter_by(tenant_id=auth.tenant_id).order_by(TenantAPIKeyRecord.id.desc()).all()
    return {
        "count": len(rows),
        "api_keys": [
            {
                "id": k.id,
                "name": k.name,
                "key_prefix": k.key_prefix,
                "role": k.role,
                "is_revoked": k.is_revoked,
                "last_used_at": k.last_used_at.isoformat() if k.last_used_at else None,
            }
            for k in rows
        ],
    }


@router.delete("/v1/auth/api-keys/{key_id}", tags=["Auth & Team"])
def revoke_api_key(
    key_id: int,
    auth: AuthContext = Depends(require_roles("owner")),
    db: Session = Depends(get_db),
):
    row = db.query(TenantAPIKeyRecord).filter_by(id=key_id, tenant_id=auth.tenant_id).first()
    if not row:
        raise HTTPException(status_code=404, detail="API key not found.")
    row.is_revoked = True
    db.commit()
    return {"revoked": True, "id": row.id}
