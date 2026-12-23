import { useEffect, useState } from 'react'
import { ArrowRight, ArrowUpRight, BookOpen, Check, Copy, Search, X } from 'lucide-react'
import { BASE, apiReference, Brand, Link } from './shared'
import './docs.css'

const sections = [
  {
    id: 'quickstart',
    title: 'Quickstart',
    summary: 'Follow a supplier delay from a purchase order to a reviewed decision.',
    steps: [
      [
        'Create a workspace',
        'Try the dashboard demo without signing up. Sample changes stay in this browser tab. For a real workspace, sign up with your work email as its owner.',
      ],
      [
        'Seed demo data',
        'The public demo already includes PO-2026-0891. In an empty signed-in workspace, select Seed Demo Workspace in Control Tower to load sample records.',
      ],
      [
        'Process a supplier update',
        'Open Inbox Triage, select Partial shipment, keep Standalone CSV selected, then choose Process signal.',
      ],
      [
        'Review the result',
        'Open the proposal in Decision Queue. Review the recommended quantities, estimated impact, critic verdict, policy reasons, and execution details.',
      ],
    ],
    callout:
      'In the browser demo, approve the sample plan and record 40 units, then 60. Check the updated balances and decision trace. Reset demo restores the sample data. Forecasts, risk checks and ERP actions are simulated.',
    links: [...(BASE ? [['Create a workspace', '/signup']] : []), ['Preview the dashboard', '/preview']],
  },
  {
    id: 'inventory-csv',
    title: 'Import inventory CSV',
    summary: 'In ERP Connectors, paste inventory CSV or choose a file, then run the inventory import.',
    paragraphs: [
      'Use UTF-8 CSV with a header row. Each row needs sku and name. Include current_stock, unit_cost, daily_demand, and reorder_point to control the values written to the mirror. Omitted numeric columns default to 0, 10.0, 5.0, and 50, respectively. Use a numeric value when you include a numeric column.',
      'The import upserts SKUs by code. A new SKU gets primary supplier UNASSIGNED and a WH-MAIN balance equal to current_stock. An existing SKU keeps its supplier and warehouse balances while the import updates name, current stock, cost, demand, and reorder point. Review warehouse balances in SKUs & Warehouses after import.',
      'The API accepts JSON with a csv_text string at POST /v1/connectors/sync/csv and returns synced_skus. Create purchase orders and suppliers separately.',
    ],
    snippets: [
      {
        title: 'Sample inventory CSV',
        language: 'CSV',
        code: 'sku,name,current_stock,unit_cost,daily_demand,reorder_point\nDSP-042,OLED Display Module,110,28.50,9,80\nPCB-204,PCB Main Board,180,45.00,6,60',
      },
    ],
  },
  {
    id: 'purchase-orders',
    title: 'Maintain purchase orders',
    summary: 'Keep the operations mirror current so Leadlock can match supplier messages to the right order.',
    steps: [
      [
        'Check supplier and SKU records',
        'Add the supplier and SKU in Suppliers and SKUs & Warehouses. Set the primary supplier, inventory levels, demand, and warehouse balances.',
      ],
      [
        'Create or update the purchase order',
        'In Purchase Orders, enter the PO number, SKU, supplier code, target warehouse, quantity, unit price, scheduled lead time, ETA, and status. Use the same PO number when you submit the supplier update.',
      ],
      [
        'Check related risk',
        'Open Risk & Blast Radius to review master-data issues and the potential effect of a disruption across SKUs and suppliers.',
      ],
    ],
    endpoints: [
      ['GET /v1/orders', 'List workspace orders.'],
      ['POST /v1/orders', 'Create an order.'],
      ['PUT /v1/orders/{po_number}', 'Update an order by PO number.'],
    ],
  },
  {
    id: 'inbox-triage',
    title: 'Triage supplier updates',
    summary: 'Paste a supplier email, or add a PDF, CSV, or TXT attachment in Inbox Triage.',
    paragraphs: [
      'Include the PO number and the supplier’s changes to quantities, dates, or unit price. Leadlock extracts the change, matches it to a workspace PO, and evaluates recovery options when enough information is present. Review the parsed details and any ambiguity before acting.',
      'Use Standalone CSV when you want to work in the local mirror. For API submissions, reuse the same idempotency_key when retrying the same supplier event.',
    ],
    snippets: [
      {
        title: 'POST /v1/signals/email',
        language: 'JSON',
        code: JSON.stringify(
          {
            sender_email: 'dispatch@supplier.example',
            raw_text:
              'PO-2026-0891: 40 of 100 units are shipping Friday. The remaining 60 are delayed 14 days. Unit price increased from $28.50 to $30.00.',
            idempotency_key: 'supplier-ship-update-0891',
            connector: 'standalone_csv',
          },
          null,
          2,
        ),
      },
    ],
    endpoints: [
      [
        'POST /v1/signals/email-attachment',
        'Send email_body, attachment_filename, and attachment_base64 for an attachment.',
      ],
    ],
  },
  {
    id: 'approvals',
    title: 'Review proposals and safety checks',
    summary: 'Use Decision Queue to inspect the plan, decide whether to approve it, and follow execution.',
    steps: [
      [
        'Read the plan and policy tier',
        'Tier 0 can auto-execute when enabled and its limits pass. Tier 1 requires buyer or owner approval. A blocked proposal is terminal and the approval action is unavailable.',
      ],
      [
        'Review or edit the plan',
        'Use the available controls for a pending proposal. Leadlock revalidates approval and edits against current workspace data. If a price changes during review, inspect the revised plan before confirming it.',
      ],
      [
        'Check the execution result',
        'Open the decision trace for inputs, evaluation, approval, and ERP results. For an execution failure, inspect the error before retrying. Use rollback where the action supports it.',
      ],
    ],
    callout:
      'Owners set auto-execution limits, the minimum confidence and master-data health scores, and the total budget cap in Autonomy Policy.',
    endpoints: [
      ['GET /v1/proposals', 'List proposals and their action permissions.'],
      ['GET /v1/proposals/{id}/trace', 'Read the append-only decision trace.'],
      ['POST /v1/proposals/{id}/decide', 'Submit an approval or rejection.'],
    ],
  },
  {
    id: 'receipts',
    title: 'Record receipts',
    summary: 'Use Receipts & Learning after stock arrives to record what actually happened.',
    paragraphs: [
      'Enter the PO number, quantity received, actual lead time in days, and any realized stockout cost. Record partial deliveries separately. Mark a receipt final when it closes the order.',
      'Receipt records update fulfillment. Completing the order can close the forecasting and learning feedback for that order. Use a stable receipt_idempotency_key for each delivery when posting through the API.',
    ],
    snippets: [
      {
        title: 'POST /v1/receipts/record',
        language: 'JSON',
        code: JSON.stringify(
          {
            po_number: 'PO-2026-0891',
            quantity_received: 40,
            actual_lead_days: 14,
            realized_stockout_cost_usd: 0,
            receipt_idempotency_key: 'dock-receipt-0891-01',
            is_final_receipt: false,
          },
          null,
          2,
        ),
      },
    ],
  },
  {
    id: 'permissions',
    title: 'Workspace permissions',
    summary: 'The workspace role controls which pages and actions a user or API key can access.',
    table: {
      headers: ['Role', 'Access'],
      rows: [
        [
          'Viewer',
          'Read the dashboard, purchase orders, inventory, supplier data, proposals, traces, risk, and policy.',
        ],
        [
          'Buyer',
          'Also maintain operational records, process supplier updates, decide proposals, record receipts, and run supported imports.',
        ],
        [
          'Owner',
          'Also manage workspace members and API keys, connector configuration, autonomy policy, and supported deletes.',
        ],
      ],
    },
    paragraphs: [
      'Owners add members and set their roles in Team & API Keys. The API enforces role and workspace access even when a request comes from outside the dashboard.',
    ],
  },
  {
    id: 'erp-connectors',
    title: 'ERP connectors',
    summary:
      'Choose a connector in ERP Connectors based on where you want the data and approved actions to go.',
    table: {
      headers: ['Mode', 'Behavior'],
      rows: [
        ['Standalone CSV', 'Uploads inventory from CSV and records actions locally.'],
        ['Zoho sandbox', 'Uses an isolated mock transport for sample Zoho data and writebacks.'],
        [
          'Zoho live',
          'Uses the base URL, organization ID, access token, and live-mode setting configured by an owner. Approved actions can affect the connected Zoho organization.',
        ],
        [
          'Generic webhook',
          'Sends approved action payloads to your configured outbound webhook URL. Map those operations in your own ERP adapter.',
        ],
      ],
    },
    paragraphs: [
      'The Zoho pull reports counts and samples of open purchase orders and items. Use CSV, signed inbound events, or the REST API to maintain the local mirror. Before replaying a failed live write, check whether the downstream system already applied it.',
    ],
    endpoints: [
      [
        'POST /v1/connectors/sync/zoho',
        'Pull using the mock sandbox. Use ?live=true for a configured live connection.',
      ],
    ],
  },
  {
    id: 'api-keys-webhooks',
    title: 'API keys and webhooks',
    summary: 'Use scoped API keys for REST calls and signed events for inbound ERP updates.',
    paragraphs: [
      'In Team & API Keys, an owner can create a key with a workspace role or revoke an existing key. Copy the full key when it appears and store it on your server. The key list displays its prefix.',
      'For webhooks, use the inbound path shown in ERP Connectors and send JSON with an event_type and data. The server verifies X-Leadlock-Signature against the hexadecimal HMAC-SHA256 of the raw request body using the configured secret. Send a stable X-Idempotency-Key header or event_id for each event so retries can be deduplicated.',
      'Supported inbound event types are purchase_order_upsert, stock_adjustment, and purchase_receive. A stock_adjustment sets the given warehouse balance to the submitted quantity.',
    ],
    snippets: [
      {
        title: 'Read the dashboard summary',
        language: 'Shell',
        code: `curl -H "X-API-Key: $LEADLOCK_API_KEY" "${BASE || '$LEADLOCK_API_URL'}/v1/dashboard/summary"`,
      },
      {
        title: 'Example inbound inventory event',
        language: 'JSON',
        code: JSON.stringify(
          {
            event_type: 'stock_adjustment',
            event_id: 'inventory-count-042',
            data: { sku: 'DSP-042', warehouse: 'WH-MAIN', quantity: 40 },
          },
          null,
          2,
        ),
      },
    ],
    endpoints: [
      [
        'POST /v1/webhooks/erp/{tenant_id}/{connector}',
        'Send signed ERP events. Get the tenant-specific path from connector settings.',
      ],
    ],
  },
  {
    id: 'troubleshooting',
    title: 'Troubleshooting',
    summary: 'Find the next step from the error or status shown in your workspace.',
    table: {
      headers: ['What you see', 'What to check'],
      rows: [
        [
          '401 or 403',
          'Sign in again if your session expired. Check your role or confirm that the API key is active and belongs to the intended workspace. For webhooks, verify the signature and exact body bytes.',
        ],
        [
          'CSV import fails',
          'Verify the header names and that each row has a SKU, name, and valid numeric values. Check the error for the row that needs correction.',
        ],
        [
          'Supplier update needs review',
          'Confirm the PO exists in the workspace and the message contains the order number, changed quantities, timing, and price where relevant.',
        ],
        [
          'Approval conflicts',
          'Refresh the proposal and review the current plan, price, policy reasons, and action permissions before trying again.',
        ],
        [
          'API or forecasting unavailable',
          'Check GET /health and the API logs. On a self-hosted setup, confirm the configured API URL and that the required offline forecast artifact is installed.',
        ],
      ],
    },
  },
]

const navigation = [
  ['Workspace', ['quickstart', 'inventory-csv', 'purchase-orders', 'inbox-triage', 'approvals', 'receipts']],
  ['Administration', ['permissions', 'erp-connectors', 'api-keys-webhooks', 'troubleshooting']],
]

function Snippet({ title, language, code }) {
  const [status, setStatus] = useState('')

  async function copy() {
    try {
      await navigator.clipboard.writeText(code)
      setStatus('Copied')
    } catch {
      setStatus('Select the snippet to copy')
    }
  }

  return (
    <div className="docs-snippet">
      <div className="docs-snippet-bar">
        <span>{title}</span>
        <button type="button" onClick={copy} aria-label={`Copy ${title}`}>
          {status === 'Copied' ? <Check size={14} /> : <Copy size={14} />}
          <span aria-live="polite">{status || 'Copy'}</span>
        </button>
      </div>
      <pre tabIndex={0} aria-label={`${language} example`}>
        <code>{code}</code>
      </pre>
    </div>
  )
}

function Guide({ guide }) {
  return (
    <section className="docs-guide" id={guide.id} aria-labelledby={`${guide.id}-title`}>
      <h2 id={`${guide.id}-title`}>{guide.title}</h2>
      <p className="docs-guide-summary">{guide.summary}</p>
      {guide.paragraphs?.map((paragraph) => (
        <p key={paragraph}>{paragraph}</p>
      ))}
      {guide.steps && (
        <ol className="docs-steps">
          {guide.steps.map(([title, text]) => (
            <li key={title}>
              <strong>{title}</strong>
              <span>{text}</span>
            </li>
          ))}
        </ol>
      )}
      {guide.table && (
        <div className="docs-table-wrap">
          <table>
            <thead>
              <tr>
                {guide.table.headers.map((header) => (
                  <th key={header} scope="col">
                    {header}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {guide.table.rows.map(([name, description]) => (
                <tr key={name}>
                  <th scope="row">{name}</th>
                  <td>{description}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {guide.snippets?.map((snippet) => (
        <Snippet key={snippet.title} {...snippet} />
      ))}
      {guide.endpoints && (
        <dl className="docs-endpoints">
          {guide.endpoints.map(([endpoint, description]) => (
            <div key={endpoint}>
              <dt>
                <code>{endpoint}</code>
              </dt>
              <dd>{description}</dd>
            </div>
          ))}
        </dl>
      )}
      {guide.callout && (
        <aside className="docs-callout">
          <BookOpen size={17} />
          <span>{guide.callout}</span>
        </aside>
      )}
      {guide.links && (
        <div className="docs-quick-links">
          {guide.links.map(([label, to]) => (
            <Link key={to} to={to}>
              {label}
              <ArrowRight size={15} />
            </Link>
          ))}
        </div>
      )}
    </section>
  )
}

export default function Docs() {
  const [query, setQuery] = useState('')
  const [active, setActive] = useState(() => location.hash.slice(1) || 'quickstart')
  const terms = query.trim().toLowerCase().split(/\s+/).filter(Boolean)
  const results = sections.filter((guide) =>
    terms.every((term) => JSON.stringify(guide).toLowerCase().includes(term)),
  )

  // Anchors initiate navigation. Tracking the reading position must never initiate another jump.
  useEffect(() => {
    function jump() {
      document.getElementById(location.hash.slice(1))?.scrollIntoView({ behavior: 'instant' })
    }
    const frame = requestAnimationFrame(jump)
    window.addEventListener('popstate', jump)
    return () => {
      cancelAnimationFrame(frame)
      window.removeEventListener('popstate', jump)
    }
  }, [])
  useEffect(() => {
    const guides = Array.from(document.querySelectorAll('.docs-guide'))
    const header = document.querySelector('.docs-header')
    let frame
    function read() {
      frame = 0
      const line = header.getBoundingClientRect().bottom + Math.min(120, innerHeight * 0.15)
      const bottom = scrollY + innerHeight >= document.documentElement.scrollHeight - 2 && scrollY > 0
      const current = bottom
        ? guides.at(-1)
        : guides.findLast((guide) => guide.getBoundingClientRect().top <= line) || guides[0]
      setActive(current?.id)
    }
    function schedule() {
      if (!frame) frame = requestAnimationFrame(read)
    }
    const resize = new ResizeObserver(schedule)
    resize.observe(document.querySelector('.docs-main'))
    window.addEventListener('scroll', schedule, { passive: true })
    window.addEventListener('resize', schedule)
    schedule()
    return () => {
      resize.disconnect()
      window.removeEventListener('scroll', schedule)
      window.removeEventListener('resize', schedule)
      cancelAnimationFrame(frame)
    }
  }, [query])
  useEffect(() => {
    const link = document.querySelector('.docs-sidebar [aria-current]')
    if (!link) return
    const nav = link.closest('nav'),
      box = nav.getBoundingClientRect(),
      item = link.getBoundingClientRect()
    if (item.bottom > box.bottom) nav.scrollTop += item.bottom - box.bottom + 10
    else if (item.top < box.top) nav.scrollTop -= box.top - item.top + 10
  }, [active])

  return (
    <div className="leadlock-docs">
      <header className="docs-header">
        <div>
          <Brand />
          <span className="docs-header-section">Documentation</span>
        </div>
        <nav aria-label="Primary">
          {BASE && <Link to="/preview">Dashboard demo</Link>}
          <Link to={BASE ? '/dashboard' : '/preview'} className="docs-open">
            {BASE ? 'Open workspace' : 'Dashboard demo'} <ArrowRight size={15} />
          </Link>
        </nav>
      </header>
      <div className="docs-layout">
        <aside className="docs-sidebar">
          <nav aria-label="Documentation sections">
            {navigation.map(([group, ids]) => {
              const guides = results.filter((guide) => ids.includes(guide.id))
              return (
                guides.length > 0 && (
                  <div className="docs-nav-group" key={group}>
                    <h2>{group}</h2>
                    {guides.map((guide) => (
                      <a
                        key={guide.id}
                        href={`#${guide.id}`}
                        aria-current={active === guide.id ? 'location' : undefined}
                      >
                        {guide.title}
                      </a>
                    ))}
                  </div>
                )
              )
            })}
            <a className="docs-reference" href={apiReference} target="_blank" rel="noreferrer">
              {BASE ? 'Interactive API reference' : 'API reference'} <ArrowUpRight size={15} />
            </a>
          </nav>
        </aside>
        <main className="docs-main">
          <div className="docs-hero">
            <h1>Leadlock documentation</h1>
            <p>Set up your workspace, review supplier disruptions, and connect your operations data.</p>
            <div className="docs-search" role="search" aria-label="Documentation">
              <Search size={17} />
              <input
                type="search"
                placeholder="Search the docs"
                aria-label="Search the docs"
                value={query}
                onChange={(event) => setQuery(event.target.value)}
              />
              {query && (
                <button type="button" onClick={() => setQuery('')} aria-label="Clear search">
                  <X size={16} />
                </button>
              )}
            </div>
            {terms.length > 0 && (
              <p className="docs-search-status" role="status">
                {results.length} {results.length === 1 ? 'section' : 'sections'} found
              </p>
            )}
          </div>
          {results.map((guide) => (
            <Guide key={guide.id} guide={guide} />
          ))}
          {!results.length && (
            <p className="docs-no-results">
              No sections match your search. Try a term such as “purchase order” or “CSV”.
            </p>
          )}
        </main>
      </div>
    </div>
  )
}
