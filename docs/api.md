# Leadlock API & RBAC Reference

When running locally with `uvicorn api.main:app --workers 2 --port 8001`, interactive OpenAPI documentation is available at `http://localhost:8001/docs` (schema at `/openapi.json`).

## Authentication and RBAC

All protected endpoints resolve to a single tenant-scoped identity (`AuthContext`) using any of three authentication methods:

1. **Built-in email and password JWT**: `HS256` bearer token issued by `POST /v1/auth/signup` and `POST /v1/auth/login` (`Authorization: Bearer <token>`). Passwords use PBKDF2-SHA256 (200,000 iterations).
2. **Dynamic.xyz JWKS JWT**: `RS256` token verified via JWKS when `DYNAMIC_ENVIRONMENT_ID` or `DYNAMIC_JWKS_URL` is configured in `.env`.
3. **Scoped tenant API keys**: Passed via `X-API-Key: ll_live_...`. Keys are SHA-256 hashed at rest and shown in plaintext only once at creation.

Three workspace roles control access:

- `viewer`: Read-only access to dashboard KPIs, suppliers, SKUs, POs, signals, proposals, decision traces, master-data health audits, blast-radius graphs, and policy settings.
- `buyer`: Everything in `viewer`, plus demo seeding, supplier/SKU/PO creation and updates, email/attachment ingestion, proposal approval/edit/rejection/retry/rollback, receipt recording, and CSV/Zoho sync pulls.
- `owner`: Everything in `buyer`, plus autonomy policy updates, ERP connector configuration, workspace member management, tenant API key creation/revocation, and supplier/SKU deletion.

## Endpoint Matrix

### System and Authentication

| Method & Path | Role | Summary |
| :--- | :--- | :--- |
| `GET /health` | Public | Service status, Rust PyO3 availability, loaded model/schema versions, DB and Dynamic.xyz status |
| `POST /v1/auth/signup` | Public | Provision a new tenant workspace and owner account (validates email format); returns JWT |
| `POST /v1/auth/login` | Public | Authenticate email/password (rate-limited after 5 failed attempts per 60s); returns JWT |
| `GET /v1/auth/me` | Any auth | Inspect active tenant, workspace name, role, and auth method |
| `POST /v1/auth/link-dynamic` | Verified user | Explicitly link a verified Dynamic.xyz external identity onto an authenticated account |
| `GET /v1/auth/members` | `owner` | List active workspace users |
| `POST /v1/auth/members` | `owner` | Add a workspace member with role `owner`, `buyer`, or `viewer` |
| `DELETE /v1/auth/members/{member_id}` | `owner` | Deactivate and remove a workspace member (cannot remove self or last active owner) |
| `GET /v1/auth/api-keys` | `owner` | List tenant API key prefixes, roles, and revocation status |
| `POST /v1/auth/api-keys` | `owner` | Create a scoped tenant API key (plaintext returned once) |
| `DELETE /v1/auth/api-keys/{key_id}` | `owner` | Revoke a tenant API key |

### Dashboard, Inventory, and Purchase Orders

| Method & Path | Role | Summary |
| :--- | :--- | :--- |
| `GET /v1/dashboard/summary` | `viewer+` | KPIs, pending/blocked counts, master-data health score, CUSUM alerts, LinUCB stats, recent proposals |
| `POST /v1/demo/seed` | `buyer+` | Seed sample suppliers, multi-warehouse SKUs, `PO-2026-0891`, and historical receipts |
| `GET /v1/suppliers` | `viewer+` | List suppliers with observed late rates, ACI `alpha_t`, CUSUM stats, and rejection counts |
| `POST /v1/suppliers` | `buyer+` | Create a supplier record |
| `PUT /v1/suppliers/{supplier_code}` | `buyer+` | Update a supplier record |
| `DELETE /v1/suppliers/{supplier_code}` | `owner` | Delete a supplier record |
| `GET /v1/skus` | `viewer+` | List SKUs with multi-warehouse balances and backup suppliers (`?low_stock=true` filter supported) |
| `POST /v1/skus` | `buyer+` | Create an SKU record |
| `PUT /v1/skus/{sku_code}` | `buyer+` | Update an SKU record |
| `DELETE /v1/skus/{sku_code}` | `owner` | Delete an SKU record |
| `GET /v1/orders` | `viewer+` | List purchase orders with dynamic remaining `eta_days_from_now`, `expected_arrival_at`, and PIT forecast fields |
| `POST /v1/orders` | `buyer+` | Create a PO and persist its frozen v1 order-placement forecast |
| `PUT /v1/orders/{po_number}` | `buyer+` | Update a PO record |

### Signals, Decisions, Outbox, and Feedback

| Method & Path | Role | Summary |
| :--- | :--- | :--- |
| `GET /v1/signals` | `viewer+` | List recent inbound supplier signals and extracted fields |
| `POST /v1/signals/email` | `buyer+` | Parse supplier email text, ignore already delivered/cancelled POs, transition cancelled POs, account for active backup POs, solve MILP + Rust critic, evaluate policy gate |
| `POST /v1/signals/email-attachment` | `buyer+` | Parse email body plus base64-encoded PDF, CSV, or TXT attachment through the same decision pipeline |
| `GET /v1/proposals` | `viewer+` | List decision proposals with critic trace, policy tier, action permissions, and outbox writebacks |
| `GET /v1/proposals/{proposal_id}/trace` | `viewer+` | Return the append-only immutable decision provenance trail for a proposal |
| `POST /v1/proposals/{proposal_id}/decide` | `buyer+` | Approve (with optional inline edits) or reject a proposal after fresh-state revalidation; rejects terminal `blocked`, duplicate backup orders, and unconfirmed price drift with HTTP 409 |
| `POST /v1/proposals/{proposal_id}/retry-execution` | `buyer+` | Replay failed retryable outbox actions and reconcile expired `processing`/`rolling_back` proposals |
| `POST /v1/proposals/{proposal_id}/rollback` | `buyer+` | Reverse executed warehouse transfers for an approved or auto-executed proposal (`?connector_mode=...`) |
| `POST /v1/proposals/recover-stuck` | `buyer+` | Sweep and recover proposals stranded in `processing` or `rolling_back` past their lease expiry |
| `POST /v1/receipts/record` | `buyer+` | Atomically record an idempotent partial or final PO receipt, increment SKU and destination warehouse stock, and update Online ACI, ordered CUSUM, and LinUCB once per completed PO |

### Risk Audit, Graph, Policy, and Connectors

| Method & Path | Role | Summary |
| :--- | :--- | :--- |
| `GET /v1/audit/master-data` | `viewer+` | Compute master-data health score (0-100) and autonomy gate status |
| `GET /v1/graph/blast-radius` | `viewer+` | Query multi-echelon revenue-at-risk graph by `?supplier_code=...` or `?country=...` |
| `GET /v1/policy` | `viewer+` | Read workspace autonomy guardrails and LinUCB pull summary |
| `PUT /v1/policy` | `owner` | Update Tier-0 auto-execute toggle, unit/cost caps, min confidence, min data health, and budget cap |
| `GET /v1/connectors/config` | `owner` | Read connector configuration (secrets masked) and tenant inbound webhook path |
| `PUT /v1/connectors/config` | `owner` | Configure `standalone_csv`, `zoho_inventory` (including OAuth refresh and Zoho ID maps), or `generic_webhook` connector and unique HMAC secret |
| `POST /v1/connectors/webhook-secret/rotate` | `owner` | Generate a cryptographically random per-workspace webhook HMAC secret (plaintext returned once) |
| `POST /v1/connectors/sync/csv` | `buyer+` | Bulk upsert SKUs from CSV text (reconciles warehouse balances with `current_stock` and rejects non-finite values with HTTP 422) |
| `POST /v1/connectors/sync/zoho` | `buyer+` | Pull open POs and balances from Zoho (`?live=false` sandbox default; `?live=true` live mode) |
| `POST /v1/webhooks/erp/{tenant_id}/{connector}` | HMAC-SHA256 | Receive signed, idempotent `purchase_order_upsert`, `stock_adjustment`, or `purchase_receive` ERP events (disabled until workspace sets a unique secret; blocked when `LEADLOCK_LOCAL_ACTIONS_ONLY=1`) |

## Configuration Notes

Copy `.env.example` to `.env` if you want to customize runtime behavior:

- `LEADLOCK_DATABASE_URL`: Defaults to local SQLite WAL (`sqlite:///./leadlock.db`); accepts PostgreSQL URLs (for example Supabase or Neon).
- `LEADLOCK_JWT_SECRET`: Secret for built-in HS256 JWTs.
- `LEADLOCK_CORS_ORIGINS`: Comma-separated origins for frontend integration (defaults to `http://localhost:3000,http://localhost:5173,http://127.0.0.1:3000`).
- `LEADLOCK_LOCAL_ACTIONS_ONLY`: Set to `1` on public demo hosts to block live outbound connectors and inbound ERP webhooks.
- `DYNAMIC_ENVIRONMENT_ID` / `DYNAMIC_JWKS_URL`: Optional Dynamic.xyz Google/social login verification.
- `GEMINI_API_KEY` / `OPENAI_API_KEY`: Optional LLM extraction keys (omit both to run 100% offline with the deterministic NLP parser).
- Live Zoho Inventory credentials, OAuth refresh tokens, and Zoho `item_id`/`warehouse_id`/`vendor_id` maps are configured per workspace via `PUT /v1/connectors/config`.
