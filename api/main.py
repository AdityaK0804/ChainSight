"""Leadlock Modular FastAPI Control Plane Entrypoint.

Assembles CORS middleware, database initialization/migrations, and modular domain routers:
  - api/routers/auth.py        (health, JWT/Dynamic.xyz auth, team RBAC, API keys)
  - api/routers/inventory.py   (dashboard, CRUD, master-data audit, blast-radius graph, policy)
  - api/routers/decisions.py   (email/PDF signals, proposals, trace, approval/retry/rollback, receipts)
  - api/routers/connectors.py  (connector config, bulk CSV, Zoho sandbox/live, HMAC webhooks)

Pure ML/OR logic lives independently in `leadlock/` with zero FastAPI/SQLAlchemy dependencies.
"""

from __future__ import annotations

import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .database import init_db
from .routers import auth as auth_router
from .routers import connectors as connectors_router
from .routers import decisions as decisions_router
from .routers import inventory as inventory_router
from .services.connectors import ZOHO_SANDBOX_TRANSPORT as _ZOHO_SANDBOX  # Backward-compatible test export
from .services.forecasting import get_forecaster  # Backward-compatible export


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


app = FastAPI(
    title="Leadlock — Verifiable Neuro-Symbolic Supply-Chain Decision Engine",
    version="0.3.0",
    description=(
        "Modular multi-tenant Promise-to-Receipt decision layer sitting on top of Zoho/Odoo/SAP or CSVs. "
        "Point-in-time LightGBM + Delayed-Label Online ACI, SciPy HiGHS MILP, GIL-free Rust PyO3 CRN Critic, "
        "terminal BLOCKED guardrails, durable execution outbox, and immutable decision traces."
    ),
    lifespan=lifespan,
)

cors_origins = [
    o.strip()
    for o in os.getenv("LEADLOCK_CORS_ORIGINS", "http://localhost:3000,http://localhost:5173,http://127.0.0.1:3000").split(",")
    if o.strip()
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth_router.router)
app.include_router(inventory_router.router)
app.include_router(decisions_router.router)
app.include_router(connectors_router.router)

__all__ = ["app", "_ZOHO_SANDBOX", "get_forecaster"]
