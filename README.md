# Leadlock

**Leakage-Controlled, Constraint-Safe Neuro-Symbolic Supply-Chain Decision Engine** (`FastAPI` · `Rust / PyO3` · `LightGBM + Delayed-Label Online ACI` · `SciPy HiGHS MILP` · `Durable Outbox` · `LinUCB RL`)

Leadlock is an API-first **Promise-to-Receipt Decision Layer** that sits on top of existing ERPs (**Zoho Inventory, Odoo, Cin7, SAP** via REST/HMAC webhooks) or runs standalone via **CSV + SQLite/PostgreSQL**. It turns unstructured supplier delay emails and PDF packing slips into contract-verified recovery actions (warehouse transfers, backup split-POs, freight expedites) backed by point-in-time forecasting, exact MILP optimization, Common Random Number (CRN) Monte Carlo risk checks, and transactional outbox execution.

---

## Why Leadlock Exists (The Promise-to-Receipt Blind Spot)

Standard ERPs and inventory managers stop once a Purchase Order (PO) is created. When a supplier emails *"container delayed 2 weeks, shipping 40 of 100 now, unit price up from \$28 to \$30"*, ops teams scramble across spreadsheets—and generic LLM agents hallucinate unsafe transfers that drain donor warehouses or violate MOQs and budgets.

Leadlock bridges this gap with a **Neuro-Symbolic architecture**:
- **Neural / Statistical layer** reads messy supplier emails & PDFs (with prompt-injection protection), forecasts point-in-time delivery delay quantiles (`LightGBM` + Delayed-Label Online Adaptive Conformal Inference), detects supplier regime shifts (`Page's CUSUM`), and learns risk posture over time (`LinUCB` contextual bandit).
- **Symbolic / Deterministic layer** solves exact recovery quantities (`SciPy HiGHS MILP`), stress-tests plans across 3 CRN demand/delay regimes in a compiled **GIL-free Rust `PyO3` Monte Carlo Critic** (`self-healing` donor reserves when risk breaches), enforces hard contracts + terminal `BLOCKED` guardrails, revalidates against fresh live state on human approval, and dispatches ERP writes through a lease-fenced **Durable Outbox** with immutable provenance traces.

### Two Deployment Modes
1. **Standalone Control Plane (SMBs without a heavy ERP)**: Bulk CSV sync (`/v1/connectors/sync/csv`) or direct REST CRUD on SQLite WAL / hosted PostgreSQL (e.g., Supabase / Neon), with built-in JWT or Dynamic.xyz Google/Social sign-in.
2. **Pluggable ERP Decision Layer (Mid-Market teams on Zoho / Odoo / Cin7 / SAP)**: Real-time HMAC-SHA256 inbound webhooks (`/v1/webhooks/erp/{tenant_id}/{connector}`), scoped tenant API keys (`X-API-Key: ll_live_...`), Zoho Inventory sync (`zoho_sandbox` strictly isolated from `zoho_live`), and idempotent outbound action dispatch.

---

## Core Product Features & API Surface

Start the API (`uvicorn api.main:app --workers 2 --port 8001`) and open interactive Swagger docs at `http://localhost:8001/docs`. Configure `LEADLOCK_CORS_ORIGINS` in `.env` (defaults to `http://localhost:3000,http://localhost:5173,http://127.0.0.1:3000`) for local frontend development.

- **Authentication (3 methods → unified tenant context)**:
  1. Built-in Email/Password `HS256` JWT (`Authorization: Bearer <token>`)
  2. **Dynamic.xyz** Google/Social `RS256` JWKS JWT (`DYNAMIC_ENVIRONMENT_ID` or `DYNAMIC_JWKS_URL`)
  3. Scoped Tenant API Keys (`X-API-Key: ll_live_...`, SHA-256 hashed at rest, plaintext shown once)
- **RBAC Roles**: `viewer` (read-only) · `buyer` (ops CRUD, signals, approve/edit/reject/retry/rollback, receipts) · `owner` (policy guardrails, ERP connectors, team members, API keys, deletes).

| Product Module | Key Endpoints | Roles | Capabilities |
| :--- | :--- | :--- | :--- |
| **System & Auth** | `GET /health` · `POST /v1/auth/signup` · `POST /v1/auth/login` · `GET /v1/auth/me` · `GET/POST /v1/auth/members` · `GET/POST/DELETE /v1/auth/api-keys` | Public / `owner` | Workspace provisioning, JWT + Dynamic.xyz JWKS, team RBAC, scoped API key lifecycle |
| **Executive Dashboard** | `GET /v1/dashboard/summary` · `POST /v1/demo/seed` | `viewer+` / `buyer+` | Live KPIs, low-stock & blocked counts, master-data health score, CUSUM drift alerts, LinUCB RL stats, one-click demo workspace seeder |
| **Inventory & Orders** | `GET/POST/PUT/DELETE /v1/suppliers`, `/v1/skus` · `GET/POST/PUT /v1/orders` | `viewer+` / `buyer+` / `owner` | Multi-warehouse balances, backup supplier MOQs/lead times, automatic frozen PIT forecast (`v1`) on PO creation |
| **Inbox-to-Ledger Triage** | `GET /v1/signals` · `POST /v1/signals/email` · `POST /v1/signals/email-attachment` | `viewer+` / `buyer+` | Parse raw emails & base64 PDF/CSV/TXT attachments, detect PO/ETA slip/price delta/ambiguity/prompt-injection, version email rescores separately (`v2+`), run MILP + Rust Critic |
| **Decision Queue & Trace** | `GET /v1/proposals` · `GET /v1/proposals/{id}/trace` · `POST /v1/proposals/{id}/decide` · `/retry-execution` · `/rollback` | `viewer+` / `buyer+` | Terminal `BLOCKED` non-approvable state, inline edit revalidation against fresh inventory/price, `409` price-drift re-confirmation, atomic lease-fenced outbox execution, retry/rollback, append-only provenance trace |
| **Risk Radar & Graph** | `GET /v1/audit/master-data` · `GET /v1/graph/blast-radius` | `viewer+` | Master-data health audit (gates Tier-0 autonomy) + multi-echelon supplier/country blast-radius revenue-at-risk graph |
| **Closed-Loop Learning** | `POST /v1/receipts/record` | `buyer+` | Idempotent partial/final receipt aggregation; updates Delayed Online ACI (against frozen `v1` order bound), timestamp-ordered CUSUM, and LinUCB bandit reward once per completed PO |
| **Autonomy Policy** | `GET/PUT /v1/policy` | `viewer+` / `owner` | Configure Tier-0 auto-execute toggle, transfer cost/unit caps, min signal confidence, min data health score, and total budget cap |
| **ERP Connectors** | `GET/PUT /v1/connectors/config` · `POST /v1/connectors/sync/csv` · `POST /v1/connectors/sync/zoho` · `POST /v1/webhooks/erp/{tenant_id}/{connector}` | `owner` / `buyer+` / HMAC | CSV bulk sync, isolated `zoho_sandbox` vs `zoho_live` pull, HMAC-SHA256 verified inbound webhooks (`purchase_order_upsert`, `stock_adjustment`, `purchase_receive`) |

---

## Architecture & Failure-Path Design

Leadlock is structured as a clean **modular monolith** keeping pure ML/OR logic (`leadlock/`) completely independent of FastAPI and SQLAlchemy (`api/routers/`, `api/services/`):

### Component & Data Ownership Diagram

```mermaid
flowchart TD
    ERP["External ERP (Zoho / Odoo / SAP / CSV)"]
    Inbox["Supplier Emails & PDF Packing Slips"]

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

    subgraph Core["Pure ML / OR Engine (leadlock/ — Zero Web/ORM Deps)"]
        Parser["parser.py (NLP + PDF + Dates + Injection Shield)"]
        Feat["features.py (Single Typed OrderFeatureInput + FeatureEncoder)"]
        Forecast["forecast.py (LightGBM Quantile + Isotonic + Delayed Online ACI)"]
        Opt["optimizer.py (HiGHS MILP + CRN 3-Scenario Critic + Safe Fallback)"]
        Rust["rust/leadlock_sim (Compiled GIL-Free Rust PyO3 Monte Carlo)"]
        Policy["policy.py (Terminal BLOCKED + Per-Action Permission Matrix)"]
        Drift["drift.py & feedback.py (Ordered CUSUM + LinUCB Bandit)"]
    end

    DB[("SQLite WAL / PostgreSQL\nMirror · ll_execution_outbox · ll_decision_traces")]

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

### Decision, Revalidation, Outbox & Failure-Path Sequence

```mermaid
sequenceDiagram
    participant Buyer
    participant API as FastAPI (decisions.py)
    participant Core as MILP + CRN Critic + Policy
    participant DB as SQL DB (Proposals · Outbox · Trace)
    participant ERP as External ERP Connector

    Buyer->>API: POST /v1/signals/email
    API->>Core: Parse -> PIT Forecast (frozen v1 baseline / v2+ email rescore) -> MILP + CRN Critic
    Core-->>API: Plan + CriticVerdict (VERIFIED | SAFE_FALLBACK | NEEDS_REVIEW | BLOCKED)
    alt Critic/Contract BLOCKED
        API->>DB: Store terminal status="blocked" + immutable DecisionTrace
        API-->>Buyer: 200 (status="blocked", can_approve=false, zero ERP writes)
    else TIER_1_APPROVAL or TIER_0_AUTO
        API->>DB: Persist Proposal (plan_version=1, approval_signature) + DecisionTrace
        Buyer->>API: POST /v1/proposals/{id}/decide (optional edits + version/signature)
        API->>DB: Reject if status="blocked" (HTTP 409, zero ERP writes)
        API->>DB: Atomic CAS claim (pending_approval -> processing)
        API->>Core: Reconstruct fresh MitigationRequest + Revalidate edits/inventory/price
        alt Invalid edit / stale inventory / unconfirmed price change
            API->>DB: Revert claim (bump plan_version on price drift) + DecisionTrace
            API-->>Buyer: 409 Conflict (ZERO external ERP writes)
        else Validated plan
            API->>DB: Enqueue unique (tenant_id, idempotency_key) rows in ll_execution_outbox
            API->>ERP: Atomic lease-fenced claim (in_flight + lease_token) -> Dispatch
            alt Timeout / crash / ERP error
                API->>DB: Outbox -> failed_retryable (or stale lease recovery), Proposal -> execution_failed
                Buyer->>API: POST /v1/proposals/{id}/retry-execution (replays exact idempotency_key)
            else Confirmed ok=true
                API->>DB: Fenced finalize (succeeded + mirror_applied=true once), Proposal -> approved + Trace
            end
        end
    end
```

**Proposal Lifecycle States**: `blocked` *(terminal non-approvable)* · `pending_approval` · `auto_executed` · `processing` *(CAS claim)* · `approved` *(confirmed outbox)* · `execution_failed` *(retryable)* · `rejected` · `rolling_back` · `rolled_back`.

### Repository Structure

```text
├── api/
│   ├── main.py                # FastAPI entrypoint, CORS, lifespan DB init/migrations
│   ├── auth.py                # Built-in HS256 JWT, Dynamic.xyz RS256 JWKS, API keys, RBAC
│   ├── database.py            # SQLite WAL / PostgreSQL engine + additive column migrations
│   ├── models.py              # SQLAlchemy ORM models (Mirror, Outbox, ForecastVersion, Trace)
│   ├── schemas.py             # Typed Pydantic v2 request/response contracts
│   ├── routers/               # auth.py, inventory.py, decisions.py, connectors.py
│   └── services/              # forecasting.py, decisions.py, execution.py, feedback.py, health.py, connectors.py
├── leadlock/                  # Pure Python ML / OR engine (zero FastAPI / SQLAlchemy imports)
│   ├── features.py            # Single typed OrderFeatureInput + train-fitted FeatureEncoder
│   ├── data_loader.py         # Point-in-time event heap, group-disjoint splits, label embargo
│   ├── forecast.py            # LightGBM quantile + isotonic + Delayed-Label Online ACI
│   ├── optimizer.py           # SciPy HiGHS MILP + CRN 3-scenario self-healing Critic
│   ├── policy.py              # Terminal BLOCKED gate, approval signature, per-action permissions
│   ├── parser.py              # Deterministic NLP + PDF/CSV/TXT extractor + injection shield + LLM hook
│   ├── drift.py               # Page's CUSUM drift detector
│   ├── graph.py               # Multi-echelon supplier/country blast-radius graph
│   ├── feedback.py            # Contextual LinUCB risk-posture bandit
│   ├── simulator.py           # 7-policy, 5-seed controlled 365-day replay engine
│   └── connectors/            # ERP connector interfaces (CSV, Zoho sandbox/live, generic webhook)
├── rust/leadlock_sim/         # Native GIL-free Rust PyO3 Monte Carlo kernel
├── benchmarks/                # Reproducible benchmark harness, email corpora, Grafana k6 scripts & JSON outputs
├── scripts/                   # Offline model trainer, k6 runner, end-to-end demo trace
└── tests/                     # 36 unit, leakage, critic, revalidation, outbox/lease/fencing, RBAC & webhook tests
```

---

## Reproducible Benchmarks (Freshly Generated — Zero Hardcoded Metrics)

All results below are generated directly from [benchmarks/results/benchmark_report.json](benchmarks/results/benchmark_report.json) and [benchmarks/results/k6_comparison.json](benchmarks/results/k6_comparison.json) (`Python 3.12.16`, `4 vCPU Linux x86_64`, `global_seed=42`, `ablation_seeds=[2026..2030]`).

### 1. Point-in-Time Prospective Forecasting (Group-Disjoint Splits + Label Embargo)

- **Point-in-time leakage controls**: Event-driven min-heap history from completed orders strictly before each group's canonical placement timestamp (`outcome_ts < group_order_ts`), zero sibling-line leakage within an `Order ID`/`PO`, strict group-disjoint chronological splits, group-level label embargo (`group_completion_ts >= split_cutoff_ts` excluded from train/cal), invalid/inverted timestamps quarantined (never defaulted to a synthetic date), single typed `OrderFeatureInput` + train-fitted `FeatureEncoder` (`v2.0-pit-12`).
- **DataCo SHA-256**: `fa6d022ed437...8480aa6` (`103,095` train / `33,974` cal / `34,552` test line items; `34,385 / 11,290 / 16,839` distinct orders; `565` train & `579` cal rows embargoed; `7,754` canceled/fraud quarantined).
- **USAID SCMS SHA-256**: `918b992dd3e8...8c6a8673` (`2,561` train / `634` cal / `915` test line items; `1,745 / 372 / 292` distinct vendor POs; `198` train & `279` cal rows embargoed; `5,737` quarantined — `5,404` RDC stock draws without vendor PO date, `328` missing PO date, `5` inverted dates).

| Dataset & Model *(Evaluated on Identical Held-Out PIT Split)* | Test Line Items (Distinct Orders) | P50 MAE (d) | ROC-AUC | PR-AUC | Brier | ECE | Nominal Cov |
| :--- | :---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **DataCo** · PIT Historical Rate / MA Baseline | `34,552` (`16,839`) | `0.9846` | `0.7416` | `0.8348` | `0.1883` | `0.0060` | `91.08%` |
| **DataCo** · RandomForest *(same PIT features)* | `34,552` (`16,839`) | `0.9999` | `0.7379` | `0.8330` | `0.1900` | `0.0248` | `95.57%` |
| **DataCo** · Leadlock Conformal LightGBM *(line / order)* | `34,552` (`16,839`) | `0.9837` / `0.9873` | `0.7334` / `0.7330` | `0.7719` / `0.7748` | `0.1899` | `0.0102` | `96.21%` |
| **SCMS B2B** · PIT Historical Rate / MA Baseline | `915` (`292`) | `2.1607` | `0.5105` | `0.0312` | `0.0309` | `0.0840` | `98.58%` |
| **SCMS B2B** · RandomForest *(same PIT features)* | `915` (`292`) | `1.2500` | `0.5066` | `0.0266` | `0.0213` | `0.0124` | `93.66%` |
| **SCMS B2B** · Leadlock Conformal LightGBM *(line / order)* | `915` (`292`) | `0.2447` / `0.2979` | `0.5047` / `0.6221` | `0.0222` / `0.1011` | `0.0216` | `0.0135` | `87.65%` |

**Delayed-Label Online ACI Shock Replay** *(outcomes enter ACI strictly at shifted `outcome_ts`, NOT immediately at order placement)*:

| Dataset (Shock Injected) | Static CP Under Shock | Delayed ACI Overall Post-Shock | Delayed ACI Post-Adaptation | Adaptation Lag | Width Pre → Post |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **DataCo** (`+3.5d`) | `15.61%` | `82.53%` *(order `83.78%`)* | **`85.70%`** | `6.61d` (`373` orders) | `1.44d → 4.79d` |
| **USAID SCMS** (`+14.0d`) | `1.09%` | `63.57%` *(order `65.44%`)* | **`67.31%`** | `27.0d` (`61` orders) | `0.83d → 15.52d` |

- **Page's CUSUM Drift Early Warning** (`200` controlled trials, `+2.5d` step shift): **`100.0%`** detection, **`0.0%`** false alarms, **`13.43`** orders earlier (median `13.0`) than a 20-order rolling average.

### 2. Controlled 7-Policy Multi-Seed 365-Day Replay Ablation (`5` Seeds: `2026..2030`)

*Disclaimer: Simulated ablation pairing empirical DataCo delay pools with synthetic SKU margins and injected disruption emails — not live customer ROI. `unconstrained_heuristic_agent` is a scripted heuristic, not a live LLM.*

| Policy | Median Total Cost (`min–max`) | Stockout / Holding / Action *(median)* | Avg Working Cap | Median Fill Rate | Executed / Rejected / Hold *(5 seeds)* | Violations (Denom) | Self-Heals |
| :--- | ---: | ---: | ---: | ---: | :---: | :---: | ---: |
| 1. `static_erp` | `$211,856` (`$186k–$251k`) | `$206.5k / $5.4k / $0` | `$22,432` | `91.19%` | `0 / 0 / 132` | `0 / 0` (`0.0%`) | `0` |
| 2. `tuned_rop_baseline` | `$143,390` (`$95k–$156k`) | `$137.5k / $6.0k / $0` | `$24,945` | `94.74%` | `0 / 0 / 109` | `0 / 0` (`0.0%`) | `0` |
| 3. `point_ml_greedy` | `$142,635` (`$125k–$153k`) | `$136.6k / $6.0k / $0` | `$24,899` | `93.94%` | `0 / 0 / 117` | `0 / 0` (`0.0%`) | `0` |
| 4. `unconstrained_heuristic_agent` | `$93,558` (`$76k–$107k`) | `$83.5k / $5.8k / $4.1k` | `$24,139` | `96.29%` | `14 / 95 / 0` | **`95 / 109` (`87.16%`)** | `0` |
| 5. `conformal_milp_no_critic` | `$33,083` (`$32k–$40k`) | `$20.1k / $8.0k / $4.8k` | `$33,399` | `99.34%` | `100 / 0 / 0` | `0 / 100` (`0.0%`) | `0` |
| 6. `leadlock_fixed_balanced_arm` *(RL control)* | `$30,969` (`$25k–$32k`) | `$15.8k / $8.1k / $5.8k` | `$33,794` | `99.45%` | `103 / 0 / 1` | `0 / 104` (`0.0%`) | `56` |
| **7. `leadlock_learned_bandit`** | **`$28,569`** (`$24k–$30k`) | `$14.7k / $7.9k / $4.2k` | `$32,933` | **`99.45%`** | `99 / 0 / 0` | **`0 / 99` (`0.0%`)** | `45` |

- **Controlled deltas**: Critic vs. MILP-no-Critic = **`-6.39%`** cost; Learned LinUCB Bandit vs. Fixed Balanced Arm control = **`-7.75%`** cost (quarterly Q1→Q4 shifts are caused by the injected Q2/Q3 shock schedule and are **not** attributed to RL).

### 3. Deterministic Offline NLP Parser (Curated 100 + Independent Unseen 40 Holdout)

*Mode: `deterministic_offline_nlp_only` (`live_llm_evaluated: false`).*

| Corpus | PO Match | Event Acc | ETA Slip Exact | Price Delta Exact | Ambiguity Esc F1 | Injection Block Rate | Per-Class F1 (`6` classes) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Curated `100` emails | `100.0%` | `100.0%` | `100.0%` | `100.0%` | `1.000` | `100.0%` (`8/8`) | `1.000` across all 6 |
| Independent unseen `40` holdout | `100.0%` | `100.0%` | `100.0%` | `100.0%` | `1.000` | `100.0%` (`5/5`) | `1.000` across all 6 |

*(Note: Initial pass on the unseen 40 holdout uncovered two genuine bugs — 5-digit `PO-88412` regex truncation and `"no delay"` disqualifying confirmations — both fixed in [leadlock/parser.py](leadlock/parser.py).)*

### 4. Rust `PyO3` Parity & Live Grafana k6 Load Test

- **Compiled Rust `PyO3` vs. Pure Python** (`3` scenarios × `5` repeats = `15` paired runs, `10,000` rollouts each, matched seeds):
  - Python median **`606.19 ms`** (`mean 596.19 ± 74.91 ms`) → Rust median **`25.91 ms`** (`mean 25.58 ± 3.20 ms`)
  - Speedup: **`23.45×` median** (`range 20.14×–24.19×`), mean cost parity **`0.168%`** (`max 0.422%`), max stockout probability diff **`0.0009`**.
- **Grafana k6 Load Test** (`k6 v2.4.0`, `4 vCPU Linux`, `ramping-vus` up to `12` VUs, 75% reads / 25% full Neuro-Symbolic + 9k Rust Critic pipeline; SQLite WAL):

| Profile | Throughput | Read Latency (`p50 / p95`) | Decision Pipeline (`p50 / p95`) | Error Rate | Threshold Status (`read p95<150ms`, `dec p95<600ms`, `err<1%`) |
| :--- | ---: | ---: | ---: | ---: | :--- |
| Baseline (`1` worker) | `29.64 req/s` | `114.83 ms / 651.34 ms` | `327.49 ms / 519.99 ms` | `0.00%` (`586/586`) | **FAILED** (`exit 99`: `read p95` `651.34ms >= 150ms`) |
| Optimized (`2` workers) | `48.44 req/s` | `52.19 ms / 179.76 ms` | `245.45 ms / 394.94 ms` | `0.00%` (`933/933`) | **FAILED** (`exit 99`: `read p95` `179.76ms >= 150ms`; `decision p95` & `err` passed) |

---

## Reproducible Commands

```bash
# 1. Install dependencies & compile native Rust PyO3 kernel
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
VIRTUAL_ENV=$(pwd)/.venv .venv/bin/maturin develop --release --manifest-path rust/leadlock_sim/Cargo.toml

# 2. Train versioned offline forecaster artifact (API never retrains inside requests)
.venv/bin/python scripts/train_forecaster.py

# 3. Run all 36 unit, leakage, critic, revalidation, outbox/lease/fencing, RBAC & webhook tests
.venv/bin/pytest -v tests/

# 4. Run full reproducible benchmark suite (writes benchmarks/results/benchmark_report.json)
.venv/bin/python -m benchmarks.run_all

# 5. Run live Grafana k6 baseline vs. optimized benchmark (writes benchmarks/results/k6_comparison.json)
.venv/bin/python scripts/run_k6_benchmark.py

# 6. Run live end-to-end product trace & start API server
.venv/bin/python scripts/live_demo_trace.py
.venv/bin/uvicorn api.main:app --workers 2 --port 8001
```

---

## Honest Scope, Failures & Limitations

1. **Nominal ML lift vs. simple PIT baselines**: Under point-in-time completed-only history and live-available features, DataCo's nominal late-delivery AUC (`0.7334`) is comparable to a simple PIT corridor/mode historical baseline (`0.7416`) and RandomForest (`0.7379`). On SCMS vendor POs, LightGBM cuts MAE sharply (`0.24d` vs `2.16d` historical / `1.25d` RF), though the sparse 2014–2015 late rate makes line-item ROC/PR-AUC noisy (`0.5047 / 0.0222`; distinct-order `0.6221 / 0.1011`). Online ACI's primary benefit is **distribution-shock recovery**, subject to real transit-time **adaptation lag** (`6.61d` on DataCo, `27.0d` on SCMS). Note also that offline datasets can still contain unrecorded upstream business metadata not observable in CSV timestamps; point-in-time controls enforce temporal ordering over the columns present rather than guaranteeing universal zero leakage for arbitrary unseen data sources.
2. **Outbox delivery semantics vs. live third-party ERPs**: Atomic CAS lease + fencing tokens guarantee at-most-once local mirror mutation (`ll_skus.warehouse_balances`) and prevent concurrent duplicate dispatches. However, we do **not** claim universal production exactly-once delivery against arbitrary external ERPs: if a worker crashes after a remote write succeeds before local commit, replaying the outbox row after lease expiry only deduplicates remotely if the downstream ERP enforces `X-Idempotency-Key` (live Zoho Inventory has not been verified to honor custom idempotency headers natively, so production Zoho recovery requires a lookup/reconciliation step before replay).
3. **Unmet k6 read p95 threshold under SQLite WAL**: While 2-worker optimization cut read p95 by `72.4%` (`651.34 ms → 179.76 ms`) and decision p95 to `394.94 ms` (`0.0%` errors), `read p95 = 179.76 ms` still exceeds the `< 150 ms` k6 SLO under concurrent SQLite WAL writes on 4 vCPUs (PostgreSQL pooling or worker isolation is required to clear `< 150 ms`).
4. **Simulated replay vs. production ROI**: The 365-day replay uses empirical DataCo delay pools paired with synthetic SKU economics and injected disruption emails; live financial ROI depends on real tenant margins, MOQs, and supplier SLAs.
5. **Offline deterministic NLP vs. live LLM & Sandbox vs. Live Zoho**: Parser benchmarks evaluate deterministic offline NLP only (`live_llm_evaluated: false`). `zoho_sandbox` uses an in-memory mock transport explicitly isolated from `zoho_live`; live Zoho OAuth credentials were not tested against Zoho's production servers in CI.
