import React, { useState } from 'react'
import {
  ArrowRight,
  ArrowUpRight,
  ArrowDown,
  Package,
  Truck,
  FileCheck2,
  ClipboardList,
  Warehouse,
  LockKeyhole,
  Check,
  Braces,
  Mail,
  ChartSpline,
  Workflow,
  ShieldCheck,
  Waypoints,
  Copy,
  Menu,
  X,
  ScanLine,
  Database,
  ChevronRight,
} from 'lucide-react'
import { Brand, BASE, apiReference, Link, Badge } from './shared'
import './landing.css'
import { Illustration } from './Concepts'
import ShipmentStory from './ShipmentStory'
import Benchmarks from './Benchmarks'
import Comparison from './Comparison'
import './sections.css'
import { SortingLine, useStages, useScene, ClosingDock } from './Motion'
const repo = 'https://github.com/AdityaK0804/ChainSight'
const steps = [
  [
    ScanLine,
    'Signal parser',
    'Match the supplier update',
    'PO-2026-0891 · DSP-042',
    '40 of 100 units shipped. The remaining 60 are delayed by 14 days. Unit price increased by $1.50.',
  ],
  [
    ChartSpline,
    'PIT conformal P90',
    'Estimate the delay window',
    '+14d · reported delay',
    'Use only completed shipments available at order placement. As receipts arrive, online calibration updates the P90 margin for future orders.',
  ],
  [
    Workflow,
    'HiGHS MILP',
    'Choose the lowest-cost feasible plan',
    '35 transfer · 60 split',
    'Compare warehouse transfers, backup orders and expedited freight against available stock, order minimums and the spending cap.',
  ],
  [
    ShieldCheck,
    'Rust critic',
    'Stress-test donor inventory',
    'Donor stockout risk < 5%',
    'Replay nominal demand, a demand surge and a longer delay. If donor risk is too high, increase the reserve and solve again.',
  ],
  [
    Waypoints,
    'Policy & outbox',
    'Route the plan to a buyer',
    'TIER_1_APPROVAL',
    'The plan passed the risk checks. A buyer must approve the split order before the outbox can send it to the ERP.',
  ],
]
const tabs = [
  [
    'Read the update',
    'The parser extracts quantities, dates and prices from email, PDF, CSV or TXT. An injection shield screens instructions embedded in supplier messages.',
    'Email + attachments → PO ledger',
  ],
  ['Forecast the delay', steps[1][4], 'LightGBM · P50 / P80 / P90 · Online ACI'],
  ['Optimize and verify', steps[2][4] + ' ' + steps[3][4], 'HiGHS MILP · Rust PyO3 · 10,000 rollouts'],
  [
    'Check live constraints',
    'Buyer edits trigger a fresh inventory and pricing check. Price changes require confirmation. A blocked plan cannot be approved.',
    'Stock · MOQ · Budget · Reserve',
  ],
  [
    'Dispatch and audit',
    'A lease-fenced atomic outbox uses idempotency keys and applies local mirror updates at most once. Each stage adds a snapshot to the decision trace.',
    'Approval → Outbox → ERP',
  ],
  [
    'Learn from receipts',
    'Partial deliveries accumulate until the order closes. The final receipt updates forecast coverage, Page’s CUSUM supplier drift monitor and the four-arm LinUCB risk policy.',
    'Receipts → Calibration → Next order',
  ],
]
const events = {
  purchase_order_upsert: {
    po_number: 'PO-2026-0891',
    sku: 'DSP-042',
    supplier_code: 'SUP-SZ',
    quantity: 100,
    unit_price: 28.5,
    eta_days_from_now: 14,
  },
  stock_adjustment: { sku: 'DSP-042', warehouse: 'WH-A', quantity: 45 },
  purchase_receive: { po_number: 'PO-2026-0891', quantity_received: 40, actual_lead_days: 14 },
}
function Examples() {
  const [type, set] = useState('stock_adjustment'),
    [copied, show] = useState('')
  const json = JSON.stringify({ event_type: type, data: events[type] }, null, 2)
  return (
    <details>
      <summary>Inspect webhook payloads</summary>
      <p>
        Sign the raw JSON with HMAC-SHA256. Send X-Leadlock-Signature and X-Idempotency-Key with each POST.
      </p>
      <div className="row">
        <select
          aria-label="Webhook event"
          value={type}
          onChange={(e) => {
            set(e.target.value)
            show('')
          }}
        >
          {Object.keys(events).map((k) => (
            <option key={k}>{k}</option>
          ))}
        </select>
        <button
          onClick={async () => {
            try {
              await navigator.clipboard.writeText(json)
              show('Copied')
            } catch {
              show('Select JSON below')
            }
            setTimeout(() => show(''), 1800)
          }}
        >
          <Copy />
          {copied || 'Copy'}
        </button>
      </div>
      <pre>{json}</pre>
    </details>
  )
}
function Pipeline({ stage }) {
  const { ref, index, position, choose } = useStages(steps.length, true)
  React.useEffect(() => {
    if (stage.manual) choose(stage.index)
  }, [stage, choose])
  const step = steps[index]
  return (
    <div className="pipeline-run" ref={ref} id="pipeline">
      <section className="pipeline">
        <small>Interactive example · PO-2026-0891</small>
        <div className="pipeline-head">
          <h2>From supplier email to recovery plan.</h2>
          <span>Step 0{index + 1} / 05</span>
        </div>
        <SortingLine position={position} />
        <div className="pipeline-flow">
          {steps.map(([Icon, name], i) => (
            <button key={name} aria-pressed={index === i} onClick={() => choose(i)}>
              <Icon />
              <span>{name}</span>
              {i < 4 && <ChevronRight />}
            </button>
          ))}
        </div>
        <div className="pipeline-body">
          <div>
            <small>
              <Mail /> Supplier email
            </small>
            <h3>PO-2026-0891 · DSP-042</h3>
            <p>
              “Container stuck at port. Shipping <mark>40 of 100</mark> by Friday, remaining 60 delayed{' '}
              <mark>two weeks</mark>. Unit price up from $28.50 to <mark>$30.00</mark>.”
            </p>
          </div>
          <div key={index} aria-live="polite">
            <small>
              0{index + 1} / 05 · {step[1]}
            </small>
            <h3>{step[2]}</h3>
            <p>{step[4]}</p>
            <code>{step[3]}</code>
          </div>
          <div>
            <small>
              <ShieldCheck /> Recovery plan
            </small>
            {index < 2 ? (
              <p>Waiting for optimization…</p>
            ) : (
              <>
                <h3>
                  Transfer 35 units <code>WH-B → WH-A</code>
                </h3>
                <h3>
                  Split PO for 60 units <code>SUP-IN</code>
                </h3>
                {index >= 3 && (
                  <p>
                    Donor stockout risk <code>&lt; 5%</code>
                  </p>
                )}
                {index === 4 && (
                  <div className="row">
                    <Badge value="VERIFIED" />
                    <Badge value="TIER_1_APPROVAL" />
                  </div>
                )}
              </>
            )}
          </div>
        </div>
      </section>
    </div>
  )
}
const flows = [
  [
    [Mail, 'Email'],
    [ScanLine, 'Extract'],
    [ClipboardList, 'PO ledger'],
  ],
  [
    [Database, 'History'],
    [ChartSpline, 'Forecast'],
    [Truck, 'ETA range'],
  ],
  [
    [Warehouse, 'Stock'],
    [Workflow, 'Optimize'],
    [ShieldCheck, 'Stress test'],
  ],
  [
    [ClipboardList, 'Buyer edit'],
    [LockKeyhole, 'Recheck'],
    [FileCheck2, 'Decision'],
  ],
  [
    [FileCheck2, 'Approval'],
    [Waypoints, 'Outbox'],
    [Database, 'ERP'],
  ],
  [
    [Package, 'Receipt'],
    [ChartSpline, 'Calibrate'],
    [Truck, 'Next order'],
  ],
]

function ProductSample({ api = false }) {
  const [ref, p] = useScene()
  const [response, toggleResponse] = useState(false)
  const request = 'curl "$LEADLOCK_URL/v1/proposals" -H "X-API-Key: $LEADLOCK_KEY"'
  const [copied, setCopied] = useState(false)
  return (
    <div className="product-sample" ref={ref} style={{ '--sample': p }}>
      <div className="sample-beam" aria-hidden="true" />
      <div className="sample-window">
        {api ? (
          <>
            <div>
              <Braces /> REST API{' '}
              <button
                aria-label="Copy curl example"
                onClick={async () => {
                  try {
                    await navigator.clipboard.writeText(request)
                    setCopied(true)
                    setTimeout(() => setCopied(false), 1800)
                  } catch {
                    window.prompt('Copy this command', request)
                  }
                }}
              >
                {copied ? <Check /> : <Copy />}
                {copied ? 'Copied' : 'Copy'}
              </button>
            </div>
            {response ? (
              <>
                <code className="sample-result">PO-2026-0891 · plan</code>
                <code>transfer_qty: 35 · split_qty: 60</code>
                <button className="sample-toggle" onClick={() => toggleResponse(false)}>
                  Back to request <ArrowRight />
                </button>
              </>
            ) : (
              <>
                <code>
                  <b>GET</b> /v1/proposals
                </code>
                <code>
                  X-API-Key: <i>$LEADLOCK_KEY</i>
                </code>
                <button className="sample-toggle" onClick={() => toggleResponse(true)}>
                  200 OK · View sample response <ArrowRight />
                </button>
              </>
            )}
          </>
        ) : (
          <>
            <div>
              <ClipboardList />
              Decision Queue <span>Demo</span>
            </div>
            <div>
              <code>PO-2026-0891</code>
              <span className="review-tag">Pending approval</span>
            </div>
            <div>
              <Warehouse />
              WH-B → WH-A <b>35 units</b>
            </div>
            <div>
              <Package />
              Split order · SUP-IN <b>60 units</b>
            </div>
          </>
        )}
      </div>
    </div>
  )
}

function Architecture() {
  const { ref, index: tab, choose } = useStages(tabs.length, true)
  return (
    <div className="engine-run" ref={ref} id="architecture">
      <section className="chapter">
        <small>Decision engine</small>
        <h2>How Leadlock checks each decision.</h2>
        <div className="architecture">
          <div>
            {tabs.map(([name], i) => (
              <button aria-pressed={i === tab} key={name} onClick={() => choose(i)}>
                <code>0{i + 1}</code>
                {name}
                <ChevronRight />
              </button>
            ))}
          </div>
          <article className="panel" key={tab}>
            <div className="engine-flow">
              {flows[tab].map(([Icon, label]) => (
                <div key={label}>
                  <Icon />
                  {label}
                </div>
              ))}
            </div>
            <code>{tabs[tab][2]}</code>
            <h3>{tabs[tab][0]}</h3>
            <p>{tabs[tab][1]}</p>
            <a href="#benchmarks">
              Inspect benchmarks <ArrowDown />
            </a>
          </article>
        </div>
      </section>
    </div>
  )
}
export default function Landing() {
  const [open, toggle] = useState(false)
  const [stage, focusStage] = useState({ index: 4 })
  return (
    <div className="landing">
      <header>
        <div className="rail">
          <Brand />
          <nav className={open ? 'shown' : ''} onClick={() => toggle(false)}>
            {BASE && (
              <Link to="/login" className="mobile-signin">
                Sign in
              </Link>
            )}
            <a href="#product">Product</a>
            <a href="#pipeline">How it works</a>
            <a href="#benchmarks">Benchmarks</a>
            <Link to="/docs">Documentation</Link>
          </nav>
          <div className="row">
            {BASE && (
              <Link to="/login" className="login-link">
                Sign in
              </Link>
            )}
            <Link to={BASE ? '/signup' : '/preview'} className="btn primary">
              {BASE ? 'Get started' : 'Try demo'} <ArrowRight />
            </Link>
            <button
              aria-label="Navigation"
              aria-expanded={open}
              className="hamburger"
              onClick={() => toggle(!open)}
            >
              {open ? <X /> : <Menu />}
            </button>
          </div>
        </div>
      </header>
      <main className="rail">
        <ShipmentStory focusStage={focusStage} />
        <Pipeline stage={stage} />
        <section id="product" className="chapter">
          <small>Two ways to use Leadlock</small>
          <h2>Work in our dashboard or build into yours.</h2>
          <div className="grid2 paths">
            <article className="panel">
              <ProductSample />
              <h3>Operations dashboard</h3>
              <p>Review supplier updates and compare recovery costs in one workspace.</p>
              <ol>
                <li>Create a workspace and upload inventory by CSV, or connect your ERP.</li>
                <li>Paste an email or attach a packing slip to generate a proposal.</li>
                <li>Review the plan, track execution and record receipts.</li>
              </ol>
              <div className="path-actions">
                <Link className="btn primary" to="/dashboard">
                  Launch Control Plane <ArrowRight />
                </Link>
                <Link to="/preview">
                  Preview dashboard <ArrowUpRight />
                </Link>
              </div>
              <details>
                <summary>Can I start without an ERP?</summary>
                <p>
                  Yes. Manage suppliers, SKUs and orders directly using SQLite WAL or PostgreSQL, including
                  Supabase or Neon. Load the demo supply chain to try the workflow.
                </p>
              </details>
            </article>
            <article className="panel" id="api">
              <ProductSample api />
              <h3>API &amp; ERP integration</h3>
              <p>
                Send orders, inventory changes and receipts from your system. Retrieve proposals through the
                API.
              </p>
              <ol>
                <li>
                  Generate a scoped API key and send it as <code>X-API-Key</code>.
                </li>
                <li>Map your ERP fields to the REST API or signed webhooks.</li>
                <li>Retrieve proposals and send approved actions through a configured connector.</li>
              </ol>
              <div className="path-actions">
                <Link className="btn" to="/docs#api-keys-webhooks">
                  Integration guide <ArrowRight />
                </Link>
                <a href={apiReference} target="_blank" rel="noreferrer">
                  API reference <ArrowUpRight />
                </a>
              </div>
              <Examples />
            </article>
          </div>
          <p className="compat">
            <Database />
            Zoho Inventory has a dedicated connector with separate sandbox and live modes. Odoo, Cin7, SAP and
            custom systems require an API or webhook mapping.
          </p>
        </section>
        <Architecture />
        <Comparison />
        <Benchmarks />
        <section className="closing">
          <div>
            <small>Demo workspace</small>
            <h2>Take the buyer’s seat.</h2>
            <p>Inspect the proposal for PO-2026-0891 and see why it needs approval.</p>
            <div className="row">
              <Link className="btn primary" to="/preview">
                Explore the dashboard <ArrowRight />
              </Link>
              <Link to="/docs">
                Read the guide <ArrowUpRight />
              </Link>
            </div>
          </div>
          <ClosingDock Illustration={Illustration} />
        </section>
      </main>
      <footer>
        <div className="rail">
          <Brand />
          <span>
            Built by <a href="https://github.com/AdityaK0804">Aditya Kumar</a>
          </span>
          <a href={repo + '/issues'}>
            Contact &amp; feedback <ArrowUpRight />
          </a>
          <a href={repo}>GitHub</a>
          <Link to="/docs">Documentation</Link>
          <a href={apiReference}>API reference</a>
          <Link to="/dashboard">Launch app →</Link>
        </div>
      </footer>
    </div>
  )
}
