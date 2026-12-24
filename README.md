# Leadlock

**Live Demo:** https://leadlock-one.vercel.app

Leadlock is a supply-chain decision engine that converts unstructured supplier delay updates into constraint-checked warehouse transfers, backup split purchase orders, and freight expedites.

For example, when a supplier emails that PO-2026-0891 is delayed 14 days with 40 of 100 units shipping now and a unit price increase from \$28.50 to \$30.00, Leadlock parses the message, computes a point-in-time upper delay bound, solves an exact recovery plan across warehouses and backup suppliers, stress-tests donor stockout risk in a compiled Rust simulator, enforces approval on price or high-risk changes, and dispatches writes through a lease-fenced outbox.

![Leadlock Product Overview](docs/assets/leadlock-landing.png)

![Leadlock Operations Control Tower](docs/assets/leadlock-dashboard.png)

## Key Results

All figures come from [benchmarks/results/benchmark_report.json](benchmarks/results/benchmark_report.json) and [benchmarks/results/k6_comparison.json](benchmarks/results/k6_comparison.json). Full baselines, per-seed ranges, dataset checksums, and failed thresholds are in [docs/benchmarks.md](docs/benchmarks.md).

| Metric | Result | Evaluation Context |
| :--- | :--- | :--- |
| Delay-shock coverage (DataCo) | 15.61% → 82.53% (line-item) | Injected +3.5d shock, delayed-label Online ACI (85.70% post-adaptation, 6.61d lag) |
| Annual recovery cost (matched stock) | \$54,658 → \$28,569 (-47.7%) | Simulated 5-seed 365d replay vs. equal-stock ROP (\$32.7k vs \$32.9k stock; -80.1% vs \$143,390 standard tuned ROP; not live ROI) |
| Service fill rate (5-seed) | 99.45% (0 / 99 violations) | Simulated 365d replay (seeds 2026-2030); zero violations enforced by design via MILP + critic |
| Monte Carlo critic speed | 24.11× median speedup | Compiled Rust PyO3 (26.22 ms) vs. Python (629.81 ms) on Python 3.12 / 4 vCPU Linux, 10k rollouts, 0.168% parity (varies by Python version and CPU) |

## Workflow

Leadlock separates probabilistic inference from deterministic optimization and execution safety:

```mermaid
flowchart LR
    A["Supplier signal"] --> B["PIT forecast"]
    B --> C["MILP plan"]
    C --> D["Risk critic"]
    D --> E["Approval"]
    E --> F["ERP outbox"]
    F --> G["Receipt feedback"]
```

1. **Supplier signal**: Deterministic offline NLP (with optional LLM extraction and PDF/CSV/TXT attachment parsing) extracts PO identifiers, slip days (including word numbers, ranges, negation guards, and calendar dates), partial quantities, price deltas, and prompt-injection attempts. On the curated 100-email suite and a 40-email regression corpus after tuning (which informed parser fixes), offline extraction scores 100% on PO, event, ETA, and price fields and blocks 13 of 13 injection tests.
2. **Point-in-time forecast**: A LightGBM quantile forecaster and isotonic classifier use completed-only historical shipments with group-disjoint splits and label embargoes. Order-time bounds are frozen for delayed-label Adaptive Conformal Inference (ACI), while later supplier-email rescores are versioned separately.
3. **MILP plan and risk critic**: SciPy HiGHS solves exact transfer, backup split-PO, and expedite quantities under stock, MOQ, capacity, and budget contracts, accounting for cancellations, already-delivered POs, dynamic countdown ETAs, and active backup orders. A GIL-free Rust PyO3 Monte Carlo critic stress-tests candidates across nominal, demand-surge, and tail-delay regimes using common random numbers, tightening donor warehouse reserves when risk breaches or returning a terminal blocked state when no safe plan exists.
4. **Approval, outbox, and receipt feedback**: Proposals enforce role-based approvals, fresh-state revalidation on inline edits or price drift, lease-fenced outbox dispatch with stuck-proposal recovery, and immutable decision traces. Atomic PO receipts increment SKU and destination warehouse stock and close delayed-label ACI calibration, timestamp-ordered Page's CUSUM drift detection, and a contextual LinUCB risk-posture bandit strictly once per completed PO.

See [docs/architecture.md](docs/architecture.md) for detailed component diagrams, failure-path sequences, and the repository layout, and [docs/api.md](docs/api.md) for the complete endpoint and RBAC reference.

## Connectors and Compatibility

Leadlock runs standalone with bulk CSV import and a local SQLite WAL or PostgreSQL mirror, or sits beside an external system via webhooks:

- **Tested integrations**: Standalone CSV sync (with warehouse-balance reconciliation and finite-number validation) and an isolated in-memory Zoho Inventory mock (`zoho_sandbox`) are exercised by the automated test suite.
- **Generic webhook compatibility**: Any ERP or middleware capable of sending HMAC-SHA256 signed JSON payloads can integrate through `/v1/webhooks/erp/{tenant_id}/{connector}` once an owner generates or configures a unique workspace signing secret via `POST /v1/connectors/webhook-secret/rotate` or `PUT /v1/connectors/config`.
- **Live Zoho connector**: `zoho_live` is kept strictly separate from `zoho_sandbox`, supports OAuth2 refresh tokens and Zoho `item_id`/`warehouse_id`/`vendor_id` mapping (failing fast if live IDs are unmapped), and has not been tested against Zoho production servers in CI.

## Quickstart

### Prerequisites

- Python 3.12+ and `venv`
- Rust toolchain (`rustc` and `cargo`) for compiling the PyO3 Monte Carlo extension

### Datasets

Raw CSVs are excluded from Git and downloaded locally into `data/`:

- **DataCo** (required for offline model training and benchmarks): Download `DataCoSupplyChainDataset.csv` from [Mendeley Data V5](https://data.mendeley.com/datasets/8gx2fvg2k6/5) (Constante et al., 2019; CC BY 4.0) and place it at `data/DataCoSupplyChainDataset.csv`.
- **USAID SCMS** (required for the full benchmark suite): Originally published by USAID as Supply Chain Shipment Pricing Data (`data.usaid.gov/HIV-AIDS/Supply-Chain-Shipment-Pricing-Dataset/a3rc-nmf6`, U.S. federal open-data release; portal archived). Download `SCMS_Delivery_History_Dataset.csv` from the public [Kaggle mirror](https://www.kaggle.com/datasets/divyeshardeshana/supply-chain-shipment-pricing-data) (Kaggle lists license as Unknown; verify terms before redistribution) and place it at `data/SCMS_Delivery_History_Dataset.csv`.

### Setup, Train, Demo, and Run

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
VIRTUAL_ENV=$(pwd)/.venv .venv/bin/maturin develop --release --manifest-path rust/leadlock_sim/Cargo.toml

# Run the backend test suite (works on a fresh clone using an in-memory synthetic fixture when artifacts/ is absent)
.venv/bin/pytest -v tests/

# Train the offline DataCo forecaster artifact (required before starting the live API; never retrains inside requests)
.venv/bin/python scripts/train_forecaster.py

# Run the end-to-end walkthrough
.venv/bin/python scripts/live_demo_trace.py

# Start the API and open Swagger UI at http://localhost:8001/docs
.venv/bin/uvicorn api.main:app --workers 2 --port 8001
```

## Website and Operations Control Plane

The React client lives in [web](web/). The public site at `/` and interactive sandbox at `/preview` work without an API. The sandbox runs the workspace UI against a simulated client with per-tab session storage. Use sample data only. Reset demo restores the original records. Try Inbox Triage → Partial shipment → Process signal → open and approve the proposal → record 40 and 60 units for PO-2026-0891 using separate receipt keys. Decisions, learning, sync, and team access are illustrative. Demo keys have no privileges and no ERP requests are sent. Use text-based PDFs, TXT, CSV, or pasted text in the sandbox. Sign in at `/login` or create a workspace at `/signup` to use real tenant data.

### Local setup

1. Set up the Python environment and Rust extension as shown above. Download [DataCo V5](https://data.mendeley.com/datasets/8gx2fvg2k6/5) to `data/DataCoSupplyChainDataset.csv` and run the offline training command above. The model is required for the health endpoint and forecast-backed workflows. The native extension and training artifacts stay local.
2. From the project root, activate the virtual environment and run `python -m uvicorn api.main:app --port 8001`. On Windows you can use `.venv/Scripts/python.exe -m uvicorn api.main:app --port 8001` directly. Check [health](http://localhost:8001/health) for the model and Rust kernel status.
3. In a second terminal with Node.js 22.12+ installed, run `cd web`, `npm ci` and `npm run dev`. Open [Leadlock](http://localhost:5173). To try a local decision, create a workspace, seed demo data, then choose **Inbox Triage → Partial shipment → Process signal** with Standalone CSV selected.
4. To add a system, use **ERP Connectors** for CSV or Zoho, or configure signed webhook events. The Zoho sandbox uses a mock transport. The pull endpoint reports counts and samples. Map other ERP fields to the documented events or use a scoped key from **Team & API Keys** with the [REST API](http://localhost:8001/docs). Keep tenant keys on your server.

### Configuration and tests

- `VITE_API_URL` defaults to `http://localhost:8001` during local development. Production builds without this setting serve the public site, docs and interactive demo only. To enable sign-in, set the HTTPS API URL before building. Set the browser origin in `LEADLOCK_CORS_ORIGINS` on the API if it changes. Use a private `LEADLOCK_JWT_SECRET` outside local development.
- Optional Google sign-in requires `VITE_DYNAMIC_ENVIRONMENT_ID`, backend Dynamic JWT verification, Google enabled in Dynamic and an allowed redirect to the frontend login URL. Never put secrets into Vite environment variables.
- From `web/`, run `npm run build` and serve `dist/` with SPA fallback to `index.html`. Run `npx playwright install chromium` and `npm test` for browser checks, or set `PW_CHANNEL=chrome` to use installed Chrome. The tests start local servers on ports 5198 and 8028, use an isolated temporary SQLite database and simulate the blocked response to check the approval guard.
- The signals and proposals APIs each return the most recent 50 records. The workbench can open direct links within this window. Rollback reverses a successful warehouse transfer, without cancelling separate supplier orders or freight.

### Hosting the API

The root Dockerfile builds the Rust extension and runs one FastAPI worker. Point a Docker web service at the repository root, use `/health` for readiness and configure these runtime settings in the host's secret manager.

- `LEADLOCK_DATABASE_URL` takes the pooled PostgreSQL URL. For Neon use `sslmode=verify-full` and `sslrootcert=/etc/ssl/certs/ca-certificates.crt` in this image.
- `LEADLOCK_JWT_SECRET` must be a stable, randomly generated secret of at least 32 characters. Rotating it ends existing sessions.
- `LEADLOCK_CORS_ORIGINS` lists the allowed HTTPS frontend origins, separated by commas.
- `LEADLOCK_LOCAL_ACTIONS_ONLY=1` keeps operations in the workspace or Zoho sandbox and disables external ERP dispatch and inbound ERP webhooks. Set `VITE_LOCAL_ACTIONS_ONLY=true` alongside `VITE_API_URL` on the frontend for that configuration.
- Mount a trusted offline model as `/etc/secrets/forecast.b64`. Encode the trained pickle with `base64.b64encode(zlib.compress(model_bytes, 9))` and set `LEADLOCK_MODEL_SHA256` to the lowercase SHA-256 hex digest of the original bytes. Only use artifacts trained and verified by the service operator. Keep the model, database URL and JWT secret out of Git and frontend builds.

Verify `/health` reports the native kernel and model loaded before enabling the frontend API URL. Free services can sleep when idle, and the first sign-in may take longer. Use sample data for public trials.

## Limitations

- **Nominal ML lift**: Under strict point-in-time history, nominal DataCo late-delivery AUC (0.7334) is slightly below a simple corridor/mode historical baseline (0.7416). Conformal adaptation provides its main gain during regime shocks, subject to transit-time adaptation lag.
- **Simulated replay vs. live ROI**: The 365-day ablation pairs empirical DataCo delay distributions with synthetic SKU economics and injected disruption emails rather than live production financials. At equal working capital (\$32.7k vs \$32.9k), simulated cost drops 47.7% (vs 80.1% against the leaner standard ROP baseline).
- **Load-test read SLO**: Under Grafana k6 load testing (12 VUs on SQLite WAL, 2 workers), decision pipeline p95 passed at 394.94 ms with 0% errors, but read p95 reached 179.76 ms and failed the 150 ms threshold. PostgreSQL connection pooling is needed to clear that target.
- **External ERP delivery semantics**: Lease-fenced outbox claims prevent concurrent duplicate dispatches and guarantee at-most-once local mirror updates, but universal exactly-once remote delivery requires downstream idempotency verification or reconciliation before replay.
- **Auth recovery and live connectors**: Login is rate-limited and supports member removal, but email verification and password-reset flows are not yet built. Parser accuracy covers deterministic offline rules only; live LLM providers and live Zoho production servers were not evaluated in CI.

## Documentation

- [docs/architecture.md](docs/architecture.md): Component diagrams, failure-path sequence, and directory layout
- [docs/api.md](docs/api.md): Authentication modes, RBAC matrix, and full REST/webhook reference
- [docs/benchmarks.md](docs/benchmarks.md): Dataset checksums, same-split baselines, 8-policy 5-seed replay tables, and k6 load test details
