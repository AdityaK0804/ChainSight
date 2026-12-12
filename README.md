# ChainSight

ChainSight helps purchasing teams decide what to reorder, which deliveries need a follow-up, and where stock is held. It tracks purchase orders from creation through partial deliveries, then updates inventory when goods arrive.

**[Explore the public demo](https://chain-sight-one.vercel.app/)** · [Run locally](#run-locally) · [Deployment](#deployment) · [Design comparison](comparison/Review.md)

[![ChainSight home page with an interactive globe showing a sample shipment from Rotterdam to Singapore](images/home.webp)](https://chain-sight-one.vercel.app/)

The public preview runs on temporary sample data. Drag the globe or use the arrow keys to switch routes, then select **Explore demo**. The routes illustrate the product and do not represent live vessel positions. The screenshots below show the local version with account controls.

## Plan the day

![Operations overview showing seven low-stock products, four late orders and incoming units by day](images/overview.webp)

- **Overview** shows deliveries due over the next seven days. Select a bar to open the corresponding orders.
- **Inventory** separates stock on hand from outstanding quantities. Late orders remain visible but no longer count toward reorder coverage.
- **Suppliers** reports on-time performance from completed deliveries. Until there is delivery history, the table labels the entered rate as an estimate.
- **Alerts** keeps an acknowledged issue resolved while the same condition persists. If the condition clears and later returns, a new alert appears.

## Receive a shipment

![Receipt history showing 40 units received against an order for 100, with 60 remaining](images/receiving.webp)

In this example the buyer starts with 45 displays and orders 100. The first delivery contains 40. Recording it brings stock to 85 and leaves 60 outstanding. Confirming the second delivery brings stock to 145 and closes the order.

1. Open **Orders → Receive** and enter the number of units that arrived. Add a delivery reference and select a warehouse if applicable.
2. Check the resulting stock and outstanding quantity, then select **Confirm receipt**. A repeated submission of the same receipt cannot add stock twice.
3. Use **Locations** to transfer units between warehouses. Transfers preserve total stock. Units without an assigned location appear under **Unallocated**.
4. To follow up on an open order, select **Contact supplier**. Saving an order never sends email. Sending requires an enabled mail service, a reviewed draft and explicit confirmation.

## Workspaces and access

Each account starts with its own workspace. Matching company names never grant access. Owners create private invitation codes in **Team**. A code is bound to the invited email, expires in 72 hours and can be used once.

| Role | Read and export | Edit stock, receive orders and contact suppliers | Manage invitations |
| --- | :---: | :---: | :---: |
| Viewer | Yes | — | — |
| Editor | Yes | Yes | — |
| Owner | Yes | Yes | Yes |

The public preview disables registration, sign-in, team invitations, file uploads and outbound email. Its demo state can reset when Vercel starts a new process. Use sample values only.

## Run locally

The application uses Django 5.2, Django REST Framework, SQLite or PostgreSQL, and scikit-learn. The browser uses Django templates, vanilla JavaScript, Canvas and Chart.js. Frontend assets are bundled in the repository.

Use Python 3.11 or 3.12. From a terminal, clone the project and create a virtual environment.

```sh
git clone https://github.com/AdityaK0804/ChainSight.git
cd ChainSight
python -m venv .venv
```

Activate the environment with `.venv\Scripts\Activate.ps1` in PowerShell or `source .venv/bin/activate` on macOS and Linux.

```sh
python -m pip install -r requirements.txt
python manage.py migrate
python manage.py runserver
```

Open [localhost](http://127.0.0.1:8000/). On Windows, [Start ChainSight.cmd](Start%20ChainSight.cmd) runs migrations and starts the server after installation.

- **Explore demo** creates a disposable workspace with 5 suppliers, 15 products and 20 orders.
- **Create account** starts an empty workspace. Development email goes to the console by default.
- **[Before and after](http://127.0.0.1:8000/comparison/)** compares 18 screens using a slider, side-by-side view and zoom. You can also download [the standalone HTML viewer](comparison/ChainSight.html) and open it in a browser.

## Inventory import

Download the [example CSV](static/inventory.csv). Import accepts UTF-8 files of up to 10 MB and 5,000 product rows.

| Columns | Rules |
| --- | --- |
| `sku`, `name` | Required. An existing SKU updates its product. Duplicate SKUs in one file are rejected. |
| `category` | Required. Use `raw_material`, `component`, `finished_good` or `packaging`. |
| `current_stock`, `unit_cost` | Required. Stock must cover all units already assigned to warehouses. |
| `reorder_point`, `reorder_quantity` | Optional. New products default to 50 and 200. Blank values preserve existing settings. |

Validation runs before changes are saved. An invalid row rejects the batch and returns row-level feedback. **Export report** downloads a CSV snapshot of the active workspace.

## Risk estimates

A random forest estimates delivery delay risk. A gradient boosting model estimates stockout risk. Each model trains on 1,600 synthetic examples and is evaluated on 400 separate synthetic examples. Model scores do not establish accuracy on real purchasing data.

**Insights** compares the first eligible risk estimate with delivery against the original promised date. The purchase volume chart uses rolling seven-day totals. Its historical baseline averages each weekday over four weeks, excluding cancelled orders. Customer demand is not measured.

## API

Sign in with a Django session and provide a CSRF token for writes. Lists return 20 records per page. Results follow the active workspace and its role permissions.

| Method | Path | Result |
| --- | --- | --- |
| GET | `/api/dashboard/stats/` | Stock value, product counts, delays and alerts |
| GET | `/api/inventory/?low_stock=true` | Products at or below the reorder point |
| GET | `/api/orders/?status=delayed` | Orders with the recorded status of delayed |
| GET | `/api/suppliers/` · `/api/suppliers/<id>/` | Active suppliers or one supplier |
| GET | `/api/alerts/` | Alert history |
| POST | `/api/alerts/<id>/resolve/` | Acknowledge an alert |
| GET | `/health/` | Public readiness check for the database and schema |

## Testing

```sh
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py test
```

For full coverage, use a disposable PostgreSQL database with permission to create a separate test database. The concurrent receipt test requires PostgreSQL row locks and skips on SQLite. Run test commands sequentially so they never share an active test database.

The optional browser suite uses two accounts, test email, a supplier, warehouse transfers, mobile receiving, export and password recovery.

```sh
python -m pip install playwright
python -m playwright install chromium
python manage.py test core.tests.browser
```

## Deployment

**Vercel preview** is the default on Vercel. It uses isolated temporary SQLite storage and a process-specific signing key. The preview ignores any configured customer database. [Vercel’s Django runtime](https://vercel.com/docs/frameworks/full-stack/django) collects and serves static assets.

**Persistent service** requires a separately configured PostgreSQL database, mail provider and HTTPS host. Back up the target database and test migrations on a copy before switching traffic.

| Setting | Purpose |
| --- | --- |
| `CHAINSIGHT_MODE=live`, `DJANGO_DEBUG=False` | Enable the persistent service on Vercel and disable debugging |
| `DJANGO_SECRET_KEY`, `ALLOWED_HOSTS` | Long random secret and comma-separated trusted hostnames |
| `DATABASE_URL` | TLS-enabled PostgreSQL connection string. For Supabase, review [serverless connection pooling](https://supabase.com/docs/guides/database/connecting-to-postgres). |
| `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, `EMAIL_USE_TLS`, `DEFAULT_FROM_EMAIL` | Account verification and password recovery |
| `SUPPLIER_EMAIL_ENABLED=True` | Optional external supplier mail. Leave off until sender and delivery are verified. |
| `TRACK_ACTIVITY=True` | Optional aggregate daily counts of visits, demos, registrations and first orders |

Store credentials in deployment secrets. Run `python manage.py check --deploy`, `python manage.py migrate --noinput` and `python manage.py collectstatic --noinput` in the release environment. Verify `/health/`, authentication and a test receipt after release. Configure Google or Microsoft OAuth only if the provider application and callback URLs are available.

The optional [Render blueprint](render.yaml) specifies paid resources and runs migrations before release. Review pricing before provisioning. HSTS subdomain coverage and preloading are opt-in because they depend on domain-wide HTTPS readiness.

### Maintenance

- Schedule `python manage.py cleanup_demos` daily to remove expired demo workspaces and old request counters.
- Run `python manage.py run_risk_analysis` to refresh time-sensitive alerts across workspaces.
- Use `python manage.py createsuperuser` for platform administration. Shared model retraining requires a superuser.
- Migration 0002 preserves legacy rows without an assigned owner. If every unowned record belongs to one verified account, run `python manage.py adopt_legacy owner@example.com` with that account’s exact username. Mixed datasets need a separate ownership mapping.

## Credits

Created by [Aditya Kumar](https://github.com/AdityaK0804). The globe uses [Natural Earth](https://www.naturalearthdata.com/about/terms-of-use/) land data sampled from [world-atlas](https://github.com/topojson/world-atlas). Authentication photography by [Bent Van Aeken](https://unsplash.com/photos/an-aerial-view-of-a-cargo-ship-in-the-ocean-0A7YwYhZhWw) under the [Unsplash License](https://unsplash.com/license). Inter, Source Serif 4, Lucide and Chart.js licenses are included in [static](static/).
