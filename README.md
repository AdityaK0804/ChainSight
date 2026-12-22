# Leadlock

**Verifiable Neuro-Symbolic Supply-Chain Decision Engine** (`FastAPI` · `Rust / PyO3` · `LightGBM + Conformal ACI` · `SciPy HiGHS MILP` · `LinUCB RL`)

Leadlock is an API-first **Promise-to-Receipt Decision Layer** that sits on top of existing ERPs (**Zoho Inventory, Odoo, Cin7, SAP** via REST/Webhooks) or runs standalone for small teams via **CSV + PostgreSQL/Supabase**.

It solves the gap between **unstructured supplier reality** (messy delay emails, partial shipments, PDF packing slips, surprise price hikes) and **mathematically verified recovery execution** (warehouse rebalancing, backup split-POs, or expedited freight) — with **0.0% constraint violations** and **bounded human-in-the-loop guardrails**.

---

## Architecture

```text
  Client ERP (Zoho / Odoo / SAP / CSV)       Unstructured Reality (Supplier Emails / PDFs)
                   │                                                │
                   ▼ REST / HMAC Webhooks                           ▼ POST /v1/signals/email(-attachment)
  ┌────────────────────────────────────────────────────────────────────────────────────────┐
  │                        LEADLOCK FASTAPI CONTROL PLANE (api/)                           │
  │   Auth: Free Email/Password JWT · Dynamic.xyz Google RS256 JWKS · SHA-256 X-API-Key    │
  │   RBAC: owner / buyer / viewer · Strict Tenant Isolation · Atomic CAS Double-Approve   │
  ├────────────────────────────────────────────────────────────────────────────────────────┤
  │  1. Neuro Perception  (leadlock/parser.py)    Gemini/OpenAI + Offline NLP + PDF +      │
  │                                               Calendar Dates + Prompt-Injection Shield │
  │  2. Neuro Uncertainty (leadlock/forecast.py)  LightGBM Quantile (180k DataCo + 10.3k   │
  │                                               SCMS B2B) + Online Adaptive Conformal    │
  │  3. Early Drift       (leadlock/drift.py)     Page's CUSUM + Master-Data Health Audit  │
  │  4. Symbolic Graph    (leadlock/graph.py)     Country -> Supplier -> SKU -> WH (HHI)   │
  │  5. Symbolic Solver   (leadlock/optimizer.py) SciPy HiGHS MILP (MOQ, Reserve, Budget)  │
  │  6. Self-Heal Critic  (rust/leadlock_sim/)    Compiled Rust PyO3 (GIL-free) 3-Scenario │
  │                                               Monte Carlo -> catches WH drain & fixes  │
  │  7. Guardrail + RL    (policy.py/feedback.py) Tier-0 Auto vs Tier-1 Approve + Rollback │
  │                                               + Closed-Loop LinUCB Contextual Bandit   │
  └────────────────────────────────────────────────────────────────────────────────────────┘
```

---

## Verified Local Benchmarks

Every number below is locally reproducible via `.venv/bin/python -m benchmarks.run_all` and `k6 run benchmarks/k6_load_test.js`.

### 1. Before vs. After (Legacy ChainSight Synthetic RF vs. Leadlock on 34,553 Real Out-of-Time DataCo Orders)

| Metric (Evaluated on 34,553 Real 2017–2018 Orders) | Before · Old ChainSight | After · Leadlock | Delta |
| --- | ---: | ---: | ---: |
| Late-Delivery ROC-AUC | `0.2947` | **`0.7733`** | **`+0.4786`** |
| Brier Score *(lower is better)* | `0.3088` | **`0.1747`** | **`-43.4%`** |
| Expected Calibration Error (ECE) | `23.44%` | **`0.93%`** | **`-96.0%`** |

### 2. Cross-Dataset Real-World Conformal Validation (Zero Leakage, Strict Chronological Splits)

| Dataset | Valid Orders (Train / Cal / Test) | Out-of-Time MAE / AUC | Nominal Coverage (Raw Q90 → Split CP) | Shock Injected | Coverage Under Shock (Static CP → Online ACI) |
| --- | --- | --- | --- | --- | --- |
| **DataCo Global Supply Chain** (2015–2018) | `172,765` (`103,659 / 34,553 / 34,553`) | `0.962d` / `0.7733` | `91.38% → 91.38%` | `+3.5 days` | `16.49%` → **`89.89%`** |
| **USAID SCMS B2B Procurement** (2006–2015, 43 countries) | `10,324` (`6,194 / 2,065 / 2,065`) | `11.30d` / `0.7117` | `65.23%` → **`90.02%`** | `+14.0 days` | `21.23%` → **`89.51%`** |

- **Page's CUSUM Drift Early Warning** (`200` trials, `+2.5d` hidden supplier slowdown): **`100.0%`** detection, **`0.0%`** false alarms, detected **`13.43` orders earlier** (median `13.0`) than a 20-order rolling average.

### 3. 365-Day Multi-SKU Supply-Chain Replay & 4-Way Ablation

Driven by empirical DataCo delay distributions + Q2/Q3 `+4d` port shock + messy supplier delay emails across 8 SKUs & 2 warehouses:

| Policy | Annual Total Cost | Fill Rate | Constraint Violations | Critic Self-Heals |
| --- | ---: | ---: | ---: | ---: |
| 1. Static ERP `(s, Q)` | `$158,867` | `92.29%` | `0.0%` | `0` |
| 2. Point-ML + Greedy | `$128,206` | `94.04%` | `0.0%` | `0` |
| 3. Unconstrained LLM-Style Agent | `$71,585` | `97.42%` | **`80.0%`** (`12/15`) | `0` |
| **4. Leadlock (Neuro-Symbolic + Critic + RL)** | **`$26,285`** (**`-83.45%`**) | **`99.38%`** (`+7.09 pts`) | **`0.0%`** | **`11`** |

- **Closed-Loop LinUCB RL Learning Curve**: Q1 cost `$14,058` → Q4 cost `$3,369` (**`-76.03%`**).

### 4. Inbox-to-Ledger Signal Parser (100 Diverse & Adversarial Emails)

Evaluated across 100 emails (relative/typo delays, calendar dates, partial shipments, price hikes, cancellations, confirmations, ambiguous hedges, and 8 adversarial prompt-injection attacks):
- **PO Match Accuracy**: **`99.0%`** · **Event Type Accuracy**: **`97.0%`**
- **ETA Slip Exact Match**: **`100.0%`** · **Price Delta Exact Match**: **`100.0%`**
- **Ambiguity Escalation Recall**: **`100.0%`** (`F1 = 0.9000`)
- **Prompt-Injection Block Rate**: **`100.0%`** (`8/8` blocked & routed to human review at confidence `<= 0.30`)

### 5. Systems, Compiled Rust (`PyO3`), & Live Grafana k6 Load-Test Optimization

- **Rust `PyO3` Monte Carlo Kernel** (`10,000` rollouts): Pure Python **`772.34 ms`** → Compiled Rust **`33.10 ms`** (**`23.33×` speedup**, `0.19%` statistical cost parity).
- **5,000-Row Bulk CSV Sync** (unified zero & non-zero rows): **`0.333 seconds`** (vs. `4.83s` legacy Django — **`14.5×` faster**).
- **Atomic Double-Approve Concurrency Test**: 8 simultaneous threads clicking Approve on the same millisecond → strictly **1** Zoho PO created, **7** clean idempotent replays, **0** errors.
- **Live Grafana k6 Load Test (`benchmarks/k6_load_test.js`, 12 concurrent VUs, 75% reads / 25% full Neuro-Symbolic + 9k Rust Critic pipeline)**:

| Grafana k6 Iteration | Throughput | Read Latency (`p50 / p95`) | Decision Pipeline (`p50 / p95`) | Error Rate |
| --- | ---: | ---: | ---: | ---: |
| 1. Initial Baseline (event-loop blocked, GIL held, write per read) | `21.2 req/s` | `289.0 ms / 674.7 ms` | `428.1 ms / 830.6 ms` | `0.00%` |
| 2. + Rust `py.allow_threads` + `asyncio.to_thread` + threadpool reads | `32.7 req/s` | `129.3 ms / 440.9 ms` | `284.1 ms / 491.4 ms` | `0.00%` |
| **3. + Throttled API-Key `last_used_at` writes + 2 Uvicorn workers** | **`48.3 req/s` (`2.28×`)** | **`43.7 ms / 171.4 ms` (`-74.6%`)** | **`261.8 ms / 403.3 ms` (`-51.4%`)** | **`0.00%` (`939/939` checks)** |

---

## Quick Start & Local Verification

```bash
# 1. Install dependencies & compile the native Rust PyO3 kernel
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
VIRTUAL_ENV=$(pwd)/.venv .venv/bin/maturin develop --release --manifest-path rust/leadlock_sim/Cargo.toml

# 2. Run all 24 unit, auth/RBAC, webhook, PDF, race-condition & 5,000-row tests
.venv/bin/pytest -v tests/

# 3. Run the live end-to-end product walkthrough (Signup -> Zoho -> Email -> Critic -> Approve -> ERP Webhook -> RL)
.venv/bin/python scripts/live_demo_trace.py

# 4. Launch the live FastAPI server (SQLite locally; set LEADLOCK_DATABASE_URL for free Supabase/Neon Postgres)
.venv/bin/uvicorn api.main:app --reload --port 8001
# Open interactive Swagger API docs: http://127.0.0.1:8001/docs

# 5. Run the Grafana k6 load test against a running server
LEADLOCK_BASE_URL=http://127.0.0.1:8001 k6 run benchmarks/k6_load_test.js

# 6. Reproduce all 6 ML / Ablation / Parser / Rust benchmarks (requires CSVs in data/)
.venv/bin/python -m benchmarks.run_all
```

---

## Product API Surface (38 Endpoints — Ready for Your Frontend)

- **Auth, Team & API Keys**: `POST /v1/auth/signup`, `POST /v1/auth/login`, `GET /v1/auth/me`, `GET/POST /v1/auth/members`, `GET/POST/DELETE /v1/auth/api-keys` (+ `DYNAMIC_ENVIRONMENT_ID` for Dynamic.xyz Google OAuth RS256 JWKS)
- **Dashboard**: `GET /v1/dashboard/summary`, `POST /v1/demo/seed`
- **CRUD**: `GET/POST/PUT/DELETE` for `/v1/suppliers`, `/v1/skus`, `/v1/orders`, plus `GET /v1/signals`
- **Neuro-Symbolic Decision Loop**: `POST /v1/signals/email`, `POST /v1/signals/email-attachment` (PDF/CSV/TXT), `GET /v1/proposals`, `POST /v1/proposals/{id}/decide` (CAS-locked Approve/Edit/Reject), `POST /v1/proposals/{id}/rollback`, `POST /v1/receipts/record`
- **Risk, Policy & ERP Connectors**: `GET /v1/audit/master-data`, `GET /v1/graph/blast-radius`, `GET/PUT /v1/policy`, `GET/PUT /v1/connectors/config`, `POST /v1/connectors/sync/csv`, `POST /v1/connectors/sync/zoho`, `POST /v1/webhooks/erp/{tenant_id}/{connector}` (HMAC-SHA256 verified)

## Honest Scope & Limitations
- While delay forecasting and conformal shock adaptation are validated on two real public datasets (DataCo 172k + SCMS 10.3k B2B), the 365-day dollar-cost ablation pairs real DataCo delay distributions with simulated SKU margins and injected disruption emails; real client ROI depends on actual margins, MOQs, and supplier responsiveness.
- Offline NLP parsing covers structured/semi-structured supplier emails and PDF packing slips; set `GEMINI_API_KEY` or `OPENAI_API_KEY` in `.env` to enable LLM extraction on unstructured multi-paragraph threads.
