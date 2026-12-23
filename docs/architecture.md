# Leadlock Architecture & Failure-Path Design

Leadlock is structured as a modular monolith that keeps pure machine learning and operations research code (`leadlock/`) independent of FastAPI and SQLAlchemy (`api/routers/` and `api/services/`).

## Component and Data Ownership

```mermaid
flowchart TD
    ERP["External ERP or CSV"]
    Inbox["Supplier Emails and PDF Packing Slips"]

    subgraph API["FastAPI Control Plane (api/)"]
        RAuth["routers/auth.py (JWT, Dynamic.xyz JWKS, API Keys, RBAC)"]
        RInv["routers/inventory.py (CRUD, Health Audit, Blast Radius, Policy)"]
        RDec["routers/decisions.py (Signals, Proposals, Trace, Approve, Receipts)"]
        RCon["routers/connectors.py (Config, CSV Sync, HMAC Webhooks)"]

        SFore["services/forecasting.py (Offline Artifact + PIT Feature Builder)"]
        SDec["services/decisions.py (Orchestrator + Fresh-State Revalidation)"]
        SExec["services/execution.py (Durable Outbox + Lease/Fencing + Trace)"]
        SFeed["services/feedback.py (Idempotent Partial-Receipt Aggregation)"]
        SConn["services/connectors.py (zoho_sandbox vs zoho_live Isolation)"]
    end

    subgraph Core["Pure ML and OR Engine (leadlock/)"]
        Parser["parser.py (NLP + PDF + Dates + Injection Shield)"]
        Feat["features.py (OrderFeatureInput + FeatureEncoder)"]
        Forecast["forecast.py (LightGBM Quantile + Isotonic + Delayed Online ACI)"]
        Opt["optimizer.py (HiGHS MILP + CRN 3-Scenario Critic + Safe Fallback)"]
        Rust["rust/leadlock_sim (GIL-Free Rust PyO3 Monte Carlo)"]
        Policy["policy.py (Terminal BLOCKED + Per-Action Permissions)"]
        Drift["drift.py and feedback.py (Ordered CUSUM + LinUCB Bandit)"]
    end

    DB[("SQLite WAL / PostgreSQL\nMirror, Outbox, Forecast Versions, Traces")]

    Inbox --> RDec
    ERP <--> RCon
    RDec --> SDec
    RDec --> SFeed
    RCon --> SFeed
    SDec --> Parser
    SDec --> SFore --> Feat --> Forecast
    SDec --> Opt --> Rust
    SDec --> Policy
    SDec --> SExec --> SConn --> ERP
    SFeed --> Drift
    SExec --> DB
    SFore --> DB
    SFeed --> DB
```

## Decision, Revalidation, Outbox, and Failure Paths

```mermaid
sequenceDiagram
    participant Buyer
    participant API as FastAPI (decisions.py)
    participant Core as MILP + CRN Critic + Policy
    participant DB as SQL DB (Proposals, Outbox, Trace)
    participant ERP as External ERP Connector

    Buyer->>API: POST /v1/signals/email
    API->>Core: Parse -> PIT Forecast (frozen v1 / v2+ rescore) -> MILP + CRN Critic
    Core-->>API: Plan + CriticVerdict (VERIFIED | SAFE_FALLBACK | NEEDS_REVIEW | BLOCKED)
    alt Critic or Contract BLOCKED
        API->>DB: Store terminal status="blocked" + immutable DecisionTrace
        API-->>Buyer: 200 (status="blocked", can_approve=false, zero ERP writes)
    else TIER_1_APPROVAL or TIER_0_AUTO
        API->>DB: Persist Proposal (plan_version=1, approval_signature) + DecisionTrace
        Buyer->>API: POST /v1/proposals/{id}/decide (optional edits + version/signature)
        API->>DB: Reject if status="blocked" (HTTP 409, zero ERP writes)
        API->>DB: Atomic CAS claim (pending_approval -> processing)
        API->>Core: Reconstruct fresh MitigationRequest + Revalidate edits/inventory/price
        alt Invalid edit, stale inventory, or unconfirmed price change
            API->>DB: Revert claim (bump plan_version on price drift) + DecisionTrace
            API-->>Buyer: 409 Conflict (zero external ERP writes)
        else Validated plan
            API->>DB: Enqueue unique (tenant_id, idempotency_key) rows in ll_execution_outbox
            API->>ERP: Atomic lease-fenced claim (in_flight + lease_token) -> Dispatch
            alt Timeout, crash, or ERP error
                API->>DB: Outbox -> failed_retryable (or stale lease recovery), Proposal -> execution_failed
                Buyer->>API: POST /v1/proposals/{id}/retry-execution (replays exact idempotency_key)
            else Confirmed ok=true
                API->>DB: Fenced finalize (succeeded + mirror_applied=true once), Proposal -> approved + Trace
            end
        end
    end
```

## Proposal Lifecycle and Safety Guarantees

Proposals move through explicit states: `blocked` (terminal, non-approvable), `pending_approval`, `auto_executed`, `processing` (CAS claim), `approved` (confirmed outbox), `execution_failed` (retryable), `rejected`, `rolling_back`, and `rolled_back`.

Key invariants enforced in the control plane:

- **Point-in-time forecasting and versioned rescores**: Creating a PO persists its order-time prediction (`predicted_raw_q90_delay`, `predicted_conformal_margin`, `predicted_p90_bound`) as version 1 for delayed-label Online ACI updates. Later supplier-email rescores are appended to `ll_po_forecast_versions` without overwriting the frozen order-time baseline, and live feature building counts only prior POs fully completed before the prediction timestamp.
- **Separation of hard contracts and Monte Carlo risk**: Deterministic constraint checks (stock bounds, MOQ, max split capacity, budget cap) are kept distinct from Common Random Number (CRN) Monte Carlo risk limits across nominal, demand-surge, and tail-delay regimes. If the critic's self-healing iterations exhaust without clearing a risk threshold, the candidate is never labeled `VERIFIED`; it falls back to a safe plan, `NEEDS_REVIEW`, or terminal `BLOCKED`.
- **Fresh-state revalidation**: Human approvals and inline quantity edits reconstruct the optimization problem from fresh database state and re-run validation before any outbox row is created. Unconfirmed price changes bump `plan_version` and return HTTP 409.
- **Lease-fenced outbox execution**: Outbox rows are claimed atomically via SQL compare-and-swap with a `lease_token` and `lease_expires_at` TTL. Live `in_flight` rows reject concurrent retries, zombie workers cannot finalize expired leases, and local mirror balance mutations (`ll_skus.warehouse_balances`) are applied once via a fenced `mirror_applied` guard.
- **Immutable provenance trace**: Every stage (`proposal_created`, `revalidation_rejected`, `revalidation_price_changed`, `approval_executed`, `execution_failed`, `receipt_feedback`) appends an immutable record to `ll_decision_traces`.

## Tested Connectors vs. Generic Webhook Compatibility

| Integration Path | Status | Details |
| :--- | :--- | :--- |
| Standalone CSV and SQL mirror | Tested in CI | Bulk CSV import (`POST /v1/connectors/sync/csv`) and full REST CRUD backed by SQLite WAL or PostgreSQL. |
| Zoho Inventory sandbox (`zoho_sandbox`) | Tested in CI | Per-tenant isolated in-memory mock transport with tenant/action-namespaced idempotency keys, strictly separated from live Zoho credentials. |
| Zoho Inventory live (`zoho_live`) | Implemented, untested against live Zoho | Requires tenant OAuth credentials; not verified against Zoho production servers in CI, and native `X-Idempotency-Key` support on Zoho endpoints has not been verified. |
| Generic HMAC-SHA256 webhooks | Protocol tested in CI | Any ERP or middleware (for example Odoo, Cin7, or SAP connectors) can post signed `purchase_order_upsert`, `stock_adjustment`, and `purchase_receive` events to `/v1/webhooks/erp/{tenant_id}/{connector}` and receive outbound JSON action webhooks. |

## Repository Layout

```text
├── api/
│   ├── main.py                # FastAPI entrypoint, CORS, lifespan DB init and migrations
│   ├── auth.py                # HS256 JWT, Dynamic.xyz RS256 JWKS, tenant API keys, RBAC
│   ├── database.py            # SQLite WAL / PostgreSQL engine and additive column migrations
│   ├── models.py              # SQLAlchemy ORM models (Mirror, Outbox, ForecastVersion, Trace)
│   ├── schemas.py             # Typed Pydantic v2 request and response schemas
│   ├── routers/               # auth.py, inventory.py, decisions.py, connectors.py
│   └── services/              # forecasting.py, decisions.py, execution.py, feedback.py, health.py, connectors.py
├── leadlock/                  # Pure Python ML and OR engine (no FastAPI or SQLAlchemy imports)
│   ├── features.py            # Typed OrderFeatureInput and train-fitted FeatureEncoder
│   ├── data_loader.py         # Point-in-time event heap, group-disjoint splits, label embargo
│   ├── forecast.py            # LightGBM quantile forecaster, isotonic calibration, Delayed Online ACI
│   ├── optimizer.py           # SciPy HiGHS MILP and CRN 3-scenario self-healing critic
│   ├── policy.py              # Terminal BLOCKED gate, approval signature, per-action permissions
│   ├── parser.py              # Deterministic NLP, PDF/CSV/TXT extractor, injection shield, optional LLM hook
│   ├── drift.py               # Page's CUSUM drift detector
│   ├── graph.py               # Multi-echelon supplier and country blast-radius graph
│   ├── feedback.py            # Contextual LinUCB risk-posture bandit
│   ├── simulator.py           # 7-policy, 5-seed controlled 365-day replay engine
│   └── connectors/            # Connector interfaces (CSV, Zoho sandbox/live, generic webhook)
├── rust/leadlock_sim/         # Native GIL-free Rust PyO3 Monte Carlo kernel
├── benchmarks/                # Benchmark harness, email corpora, k6 load script, and JSON outputs
├── docs/                      # Detailed architecture, API, and benchmark documentation
├── scripts/                   # Offline model trainer, k6 runner, and end-to-end demo trace
└── tests/                     # 38 unit, leakage, critic, revalidation, outbox, RBAC, isolation, and webhook tests
```
