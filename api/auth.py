"""100%-Free Multi-Tenant Auth, Dynamic.xyz JWKS Verification, Tenant API Keys, and RBAC.

Supports 3 authentication methods resolving to the same AuthContext(tenant_id, role, user_id, email):
    1. Built-in Email/Password HS256 JWT (zero external cost; works on SQLite or Supabase Postgres).
    2. Dynamic.xyz Google/Social RS256 JWKS JWT (set DYNAMIC_ENVIRONMENT_ID or DYNAMIC_JWKS_URL).
    3. Scoped Tenant API Keys via `X-API-Key: ll_live_...` (SHA-256 hashed in DB; plaintext shown once).

Roles (RBAC):
    - viewer: Read-only dashboard, proposals, suppliers, SKUs, POs, audit & blast radius.
    - buyer:  Everything viewer can do + ingest signals, CRUD ops records, Approve/Edit/Reject/Rollback.
    - owner:  Everything buyer can do + Autonomy Policy guardrails, ERP connectors, team & API keys.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional, Tuple

import jwt
from fastapi import Depends, Header, HTTPException, status
from sqlalchemy.orm import Session

from .database import get_db
from .models import TenantAPIKeyRecord, UserAccountRecord, WorkspaceRecord

VALID_ROLES = ("owner", "buyer", "viewer")
JWT_SECRET = os.getenv("LEADLOCK_JWT_SECRET", "leadlock-dev-jwt-secret-change-in-prod")
JWT_ALGORITHM = "HS256"
JWT_EXPIRY_HOURS = int(os.getenv("LEADLOCK_JWT_EXPIRY_HOURS", "24"))

_JWKS_CLIENT_CACHE: dict[str, jwt.PyJWKClient] = {}


@dataclass(frozen=True)
class AuthContext:
    tenant_id: str
    role: str
    email: str
    user_id: Optional[int] = None
    auth_method: str = "jwt"  # "jwt" | "dynamic_xyz" | "api_key"


# ── Password Hashing (Stdlib PBKDF2-SHA256, 200k iterations, zero paid deps) ─


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 200_000)
    return f"pbkdf2_sha256$200000${salt}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        scheme, iters_s, salt, expected_hex = stored_hash.split("$")
        if scheme != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), int(iters_s))
        return hmac.compare_digest(dk.hex(), expected_hex)
    except (ValueError, TypeError):
        return False


# ── Local HS256 JWT ──────────────────────────────────────────────────────────


def issue_access_token(user: UserAccountRecord) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user.id),
        "email": user.email,
        "tenant_id": user.tenant_id,
        "role": user.role,
        "iss": "leadlock",
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(hours=JWT_EXPIRY_HOURS)).timestamp()),
    }
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)


# ── Dynamic.xyz RS256 JWKS Verification (Google / Social Login) ──────────────


def get_dynamic_jwks_url() -> Optional[str]:
    explicit = os.getenv("DYNAMIC_JWKS_URL")
    if explicit:
        return explicit.strip()
    env_id = os.getenv("DYNAMIC_ENVIRONMENT_ID")
    if env_id:
        return f"https://app.dynamic.xyz/api/v0/sdk/{env_id.strip()}/.well-known/jwks"
    return None


def verify_dynamic_jwt(
    token: str,
    jwks_url: Optional[str] = None,
    public_key_override: Optional[str] = None,
) -> dict:
    """Verify a Dynamic.xyz RS256 JWT using its JWKS endpoint (or injected public key in tests)."""
    if public_key_override:
        return jwt.decode(token, public_key_override, algorithms=["RS256"], options={"verify_aud": False})

    url = jwks_url or get_dynamic_jwks_url()
    if not url:
        raise jwt.InvalidTokenError("Dynamic.xyz JWKS is not configured.")
    client = _JWKS_CLIENT_CACHE.get(url)
    if client is None:
        client = jwt.PyJWKClient(url)
        _JWKS_CLIENT_CACHE[url] = client
    signing_key = client.get_signing_key_from_jwt(token)
    return jwt.decode(token, signing_key.key, algorithms=["RS256"], options={"verify_aud": False})


def _get_or_provision_dynamic_user(db: Session, claims: dict) -> UserAccountRecord:
    sub = str(claims.get("sub") or "")
    email = str(claims.get("email") or claims.get("verified_credentials", [{}])[0].get("email") or "").strip().lower()
    if not email:
        email = f"dynamic-{sub[:12]}@users.leadlock.local"

    user = db.query(UserAccountRecord).filter_by(email=email).first()
    if user:
        if not user.external_sub and sub:
            user.external_provider = "dynamic_xyz"
            user.external_sub = sub
            db.commit()
        return user

    tenant_id = f"ws-{uuid.uuid4().hex[:10]}"
    full_name = str(claims.get("given_name") or claims.get("name") or email.split("@")[0])
    db.add(WorkspaceRecord(tenant_id=tenant_id, name=f"{full_name}'s Workspace"))
    user = UserAccountRecord(
        email=email,
        full_name=full_name,
        password_hash="",
        external_provider="dynamic_xyz",
        external_sub=sub,
        tenant_id=tenant_id,
        role="owner",
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


# ── Tenant API Keys (SHA-256 Hashed) ─────────────────────────────────────────


def generate_api_key() -> Tuple[str, str, str]:
    """Return (plaintext_key, prefix, sha256_hex). Plaintext is shown ONCE to the owner."""
    raw = f"ll_live_{secrets.token_urlsafe(24)}"
    prefix = raw[:14]
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    return raw, prefix, digest


def hash_api_key(plaintext_key: str) -> str:
    return hashlib.sha256(plaintext_key.encode("utf-8")).hexdigest()


# ── FastAPI Dependencies ─────────────────────────────────────────────────────


def get_auth_context(
    authorization: Optional[str] = Header(default=None),
    x_api_key: Optional[str] = Header(default=None),
    db: Session = Depends(get_db),
) -> AuthContext:
    """Resolve authenticated tenant + RBAC role from Bearer JWT (local or Dynamic.xyz) or X-API-Key."""
    if x_api_key:
        digest = hash_api_key(x_api_key.strip())
        key_row = db.query(TenantAPIKeyRecord).filter_by(key_hash=digest, is_revoked=False).first()
        if not key_row:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or revoked API key.")
        now_utc = datetime.now(timezone.utc)
        last = key_row.last_used_at
        if last is not None and last.tzinfo is None:
            last = last.replace(tzinfo=timezone.utc)
        if last is None or (now_utc - last).total_seconds() >= 60:
            key_row.last_used_at = now_utc
            db.commit()
        return AuthContext(
            tenant_id=key_row.tenant_id,
            role=key_row.role,
            email=f"apikey:{key_row.name}",
            user_id=None,
            auth_method="api_key",
        )

    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing authentication. Provide Authorization: Bearer <token> or X-API-Key.",
        )

    token = authorization.split(" ", 1)[1].strip()

    # 1. Try local Leadlock HS256 JWT first
    try:
        claims = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM], issuer="leadlock")
        user_id = int(claims["sub"])
        user = db.query(UserAccountRecord).filter_by(id=user_id, is_active=True).first()
        if not user:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Account inactive or not found.")
        return AuthContext(
            tenant_id=user.tenant_id,
            role=user.role,
            email=user.email,
            user_id=user.id,
            auth_method="jwt",
        )
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Access token expired.")
    except jwt.InvalidTokenError:
        pass

    # 2. Fall back to Dynamic.xyz RS256 JWKS verification if configured
    if get_dynamic_jwks_url():
        try:
            claims = verify_dynamic_jwt(token)
            user = _get_or_provision_dynamic_user(db, claims)
            return AuthContext(
                tenant_id=user.tenant_id,
                role=user.role,
                email=user.email,
                user_id=user.id,
                auth_method="dynamic_xyz",
            )
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=f"Invalid Dynamic.xyz JWT: {exc}",
            )

    raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid bearer token.")


def require_roles(*allowed_roles: str) -> Callable:
    """RBAC dependency guard (e.g., Depends(require_roles('owner', 'buyer')))."""
    allowed = set(allowed_roles)

    def _checker(auth: AuthContext = Depends(get_auth_context)) -> AuthContext:
        if auth.role not in allowed:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Role '{auth.role}' lacks permission. Requires one of: {sorted(allowed)}.",
            )
        return auth

    return _checker
