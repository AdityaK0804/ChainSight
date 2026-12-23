import seed from './demoSeed.json'
import { createProposal, decide, ingest, trace } from './demoDecisions'

const key = 'leadlock.sandbox.v1'
const open = (row) => !['delivered', 'cancelled'].includes(row.status)
const low = (row) => row.current_stock <= row.reorder_point
const id = (rows) => Math.max(0, ...rows.map((row) => row.id)) + 1

function initial() {
  const db = structuredClone(seed)
  Object.assign(db, {
    proposals: [],
    traces: [],
    receipts: [],
    members: [{ id: 1, full_name: 'Demo owner', email: 'owner@example.test', role: 'owner' }],
    api_keys: [],
    config: {
      connector_type: 'standalone_csv',
      is_live_mode: false,
      inbound_webhook_path: '/demo/webhooks/erp/preview/standalone_csv',
    },
  })
  const names = [
    'Power cable',
    'USB adapter',
    'Camera module',
    'Battery pack',
    'Charging coil',
    'Audio sensor',
    'Lens assembly',
    'Housing',
    'Thermal pad',
    'IO board',
    'Power supply',
    'Switch',
    'Motor',
    'Fan',
    'Mounting bracket',
    'Display glass',
    'Flex cable',
    'Mic module',
    'Connector',
    'Heat sink',
    'Gasket',
    'Fuse',
  ]
  names.forEach((name, i) => {
    const current_stock = i < 4 ? 15 + i * 5 : 100 + i * 4
    db.skus.push({
      ...structuredClone(db.skus[1]),
      id: i + 3,
      sku: i === 0 ? 'CBL-301' : 'PRT-' + (301 + i),
      name,
      current_stock,
      warehouse_balances: {
        'WH-A-Chennai': Math.ceil(current_stock / 2),
        'WH-B-Pune': Math.floor(current_stock / 2),
      },
    })
  })
  for (let i = 1; i < 18; i++) {
    const sku = db.skus[i]
    db.orders.push({
      ...db.orders[0],
      id: i + 1,
      po_number: 'PO-2026-0' + (891 - i),
      sku: sku.sku,
      supplier_code: sku.primary_supplier_code,
      unit_price: sku.unit_cost,
      status: 'open',
      eta_days_from_now: 3 + i,
    })
  }
  const statuses = [
    'pending_approval',
    'auto_executed',
    'blocked',
    'pending_approval',
    'execution_failed',
    ...Array(6).fill('auto_executed'),
  ]
  statuses.forEach((status, i) => {
    const proposal = createProposal(db, db.orders[i], i === 0 ? 60 : 0, status)
    proposal.expected_savings_usd = [3640, 1120, 0, 980, 420, 2150, 2400, 1720, 1900, 1800, 1800][i]
    proposal.plan.do_nothing_cost_usd = proposal.expected_savings_usd + proposal.plan.direct_action_cost_usd
    db.proposals.push(proposal)
  })
  return db
}
export function exampleSummary() {
  const snapshot = summary(initial())
  snapshot.recent_proposals = snapshot.recent_proposals.slice(0, 3)
  return snapshot
}
export function demoNeedsReset() {
  const db = JSON.parse(sessionStorage.getItem(key))
  return (
    !!db &&
    (db.edited ||
      db.receipts.length > 0 ||
      db.signals.length > 1 ||
      db.proposals[0]?.status !== 'pending_approval')
  )
}
export function resetDemo() {
  sessionStorage.removeItem(key)
}

function audit(db) {
  const issues = []
  for (const row of db.suppliers) {
    if (row.cusum_stat >= 10)
      issues.push({
        code: 'SUPPLIER_DRIFT',
        entity_id: row.supplier_code,
        entity_type: 'supplier',
        severity: 'warning',
        message: 'Observed lead times have drifted above the supplier baseline.',
      })
  }
  for (const item of db.skus) {
    if (!db.suppliers.some((s) => s.supplier_code === item.primary_supplier_code))
      issues.push({
        entity_type: 'sku',
        entity_id: item.sku,
        code: 'UNKNOWN_SUPPLIER',
        severity: 'critical',
        message: 'Assign an existing primary supplier.',
      })
  }
  const score = Math.max(0, 100 - issues.length * 4)
  return {
    issues,
    issue_count: issues.length,
    score,
    safe_for_autonomy:
      score >= db.policy.min_data_health_score && !issues.some((x) => x.severity === 'critical'),
  }
}
function summary(db) {
  const health = audit(db),
    proposals = db.proposals
  const count = (status) => proposals.filter((p) => p.status === status).length
  const order = db.orders.find((o) => o.po_number === 'PO-2026-0891')
  return {
    kpis: {
      total_skus: db.skus.length,
      low_stock_skus: db.skus.filter(low).length,
      open_pos: db.orders.filter(open).length,
      pending_approvals: count('pending_approval'),
      blocked_proposals: count('blocked'),
      auto_executed_actions: count('auto_executed'),
      projected_savings_usd: proposals.reduce(
        (sum, p) => sum + (['approved', 'auto_executed'].includes(p.status) ? p.expected_savings_usd : 0),
        0,
      ),
      master_data_health_score: health.score,
      safe_for_autonomy: health.safe_for_autonomy,
    },
    recent_proposals: proposals.slice(0, 5),
    drift_alerts: health.issues.filter((x) => x.code === 'SUPPLIER_DRIFT'),
    bandit_rl: db.policy.bandit_summary,
    shipment: order,
    shipmentProposal: proposals.find((p) => p.po_number === order?.po_number)?.id,
  }
}
function graph(db, q) {
  const type = q.has('country') ? 'country' : 'supplier_code',
    value = q.get(type)
  const affected = db.suppliers.filter((s) => s[type] === value).map((s) => s.supplier_code)
  const items = db.skus.filter((s) => affected.includes(s.primary_supplier_code))
  const exposure = items.reduce((total, s) => total + s.stockout_cost_per_unit * s.daily_demand, 0)
  return {
    trigger_type: type === 'country' ? 'country' : 'supplier',
    trigger_id: value,
    affected_suppliers: affected,
    affected_skus: items.map((s) => s.sku),
    affected_warehouses: [...new Set(items.flatMap((s) => Object.keys(s.warehouse_balances)))],
    single_sourced_skus: items.filter((s) => !s.backup_suppliers.length).map((s) => s.sku),
    daily_revenue_at_risk_usd: exposure,
    seven_day_exposure_usd: exposure * 7,
    avg_concentration_hhi: items.length
      ? items.reduce((sum, s) => sum + 1 / (1 + s.backup_suppliers.length), 0) / items.length
      : 0,
  }
}

function receipt(db, b) {
  const old = db.receipts.find((r) => r.key === b.receipt_idempotency_key)
  if (old) return { ...old, idempotent_replay: true }
  const o = db.orders.find((row) => row.po_number === b.po_number)
  const n = b.quantity_received
  if (!o || !open(o) || n < 1 || n > o.remaining_quantity)
    throw Error('Choose an open order and enter a quantity within its remaining balance.')
  const sku = db.skus.find((s) => s.sku === o.sku),
    supplier = db.suppliers.find((s) => s.supplier_code === o.supplier_code)
  if (!sku || !supplier) throw Error('Restore the SKU and supplier before recording a delivery.')
  o.received_quantity += n
  o.remaining_quantity -= n
  sku.current_stock += n
  sku.warehouse_balances[o.target_warehouse] = (sku.warehouse_balances[o.target_warehouse] || 0) + n
  const closed = b.is_final_receipt || !o.remaining_quantity
  o.status = closed ? 'delivered' : 'in_transit'
  const result = {
    key: b.receipt_idempotency_key,
    receipt_id: db.receipts.length + 1,
    po_status: o.status,
    po_number: o.po_number,
    received_quantity: o.received_quantity,
    ordered_quantity: o.quantity,
    feedback_closed: closed,
    days: b.actual_lead_days,
    n,
  }
  db.receipts.push(result)
  if (closed) {
    const lead =
      db.receipts.filter((r) => r.po_number === o.po_number).reduce((total, r) => total + r.days * r.n, 0) /
      o.received_quantity
    const delay = lead - o.scheduled_days,
      missed = delay > o.predicted_p90_bound
    supplier.aci_alpha_t = Math.min(0.99, Math.max(0.01, supplier.aci_alpha_t + (missed ? -0.009 : 0.001)))
    supplier.cusum_stat = Math.max(0, supplier.cusum_stat + delay - 1)
    supplier.observed_mean_delay = (supplier.observed_mean_delay + delay) / 2
    result.aggregated_actual_lead_days = lead
    result.aci_update = {
      bound_used: o.predicted_p90_bound,
      base_upper_pred: o.predicted_raw_q90_delay,
      residual_score: delay - o.predicted_raw_q90_delay,
      missed,
      new_alpha_t: supplier.aci_alpha_t,
      new_margin: o.predicted_conformal_margin + (missed ? 1 : 0),
    }
    result.cusum_drift = { ...supplier, threshold: 10, alarm: supplier.cusum_stat >= 10 }
    const executed = db.proposals.find(
      (p) => p.po_number === o.po_number && ['approved', 'auto_executed'].includes(p.status),
    )
    if (executed) {
      const bandit = db.policy.bandit_summary
      const reward = executed.expected_savings_usd - b.realized_stockout_cost_usd
      bandit.recent_mean_reward =
        (bandit.recent_mean_reward * bandit.total_updates + reward) / (bandit.total_updates + 1)
      bandit.total_updates++
      bandit.pulls[1]++
      result.bandit_reward_closed = true
    }
  }
  for (const p of db.proposals.filter((p) => p.po_number === o.po_number))
    trace(db, p, 'receipt_feedback', { receipt: result })
  return result
}

function inventory(db, page, code, method, b, q) {
  const rows = db[page],
    field = { orders: 'po_number', skus: 'sku', suppliers: 'supplier_code' }[page]
  if (method === 'GET') {
    const filtered = rows.filter(
      (o) => (!q.has('status') || q.get('status') === o.status) && (!q.has('low_stock') || low(o)),
    )
    return { count: filtered.length, [page]: filtered }
  }
  const row = rows.find((r) => r[field] === (code || b[field]))
  if (method === 'DELETE') {
    if (
      db.orders.some((o) => o[field] === code) ||
      db.skus.some(
        (s) => s.primary_supplier_code === code || s.backup_suppliers.some((x) => x.supplier_id === code),
      )
    )
      throw Error('This record is still used by an order or SKU.')
    db[page] = rows.filter((r) => r !== row)
    return {}
  }
  if (method === 'POST' && row) throw Error('This identifier already exists.')
  if (method === 'PUT' && !row) throw Error('Unknown record.')
  const record = { ...structuredClone(seed[page][0]), ...row, ...b, id: row?.id ?? id(rows) }
  if (page === 'orders') {
    if (
      !db.skus.some((s) => s.sku === b.sku) ||
      !db.suppliers.some((s) => s.supplier_code === b.supplier_code)
    )
      throw Error('Use an existing SKU and supplier.')
    if (record.quantity < record.received_quantity)
      throw Error('Quantity is below the number already received.')
    record.remaining_quantity = record.quantity - record.received_quantity
  }
  if (row) Object.assign(row, record)
  else rows.unshift(record)
  return record
}

function csv(db, text) {
  const [header, ...lines] = text.trim().split(/\r?\n/)
  const fields = header.split(',').map((x) => x.trim())
  const defaults = { current_stock: 0, unit_cost: 10, daily_demand: 5, reorder_point: 50 }
  if (!lines.length) throw Error('Include a header and at least one inventory row.')
  for (const line of lines) {
    const cells = line.split(',').map((x) => x.trim())
    const b = {
      ...defaults,
      ...Object.fromEntries(
        fields.flatMap((f, i) => {
          if (['name', 'sku'].includes(f)) return [[f, cells[i]]]
          return Object.hasOwn(defaults, f) ? [[f, Number(cells[i])]] : []
        }),
      ),
    }
    if (
      !b.sku ||
      !b.name ||
      cells.length !== fields.length ||
      ['current_stock', 'unit_cost', 'daily_demand', 'reorder_point'].some(
        (k) => !Number.isFinite(b[k]) || b[k] < 0,
      )
    )
      throw Error('Use the sample CSV columns with nonnegative values and no embedded commas.')
    const existing = db.skus.find((s) => s.sku === b.sku)
    inventory(db, 'skus', b.sku, existing ? 'PUT' : 'POST', {
      ...existing,
      ...b,
      warehouse_balances: existing?.warehouse_balances || { 'WH-MAIN': b.current_stock },
      backup_suppliers: existing?.backup_suppliers || [],
      primary_supplier_code: existing?.primary_supplier_code || 'UNASSIGNED',
    })
  }
  return { synced_skus: lines.length }
}

function route(db, path, method, b) {
  const url = new URL(path, 'https://preview.invalid')
  const [, version, page, code, action] = url.pathname.split('/').map(decodeURIComponent)
  const q = url.searchParams
  if (version !== 'v1' || b.connector === 'zoho_live' || b.is_live_mode || q.get('live') === 'true')
    throw Error('Live integrations are unavailable in the demo.')
  if (['orders', 'skus', 'suppliers'].includes(page)) return inventory(db, page, code, method, b, q)
  if (page === 'dashboard') return summary(db)
  if (page === 'audit') return audit(db)
  if (page === 'graph') return graph(db, q)
  if (page === 'policy') {
    if (method === 'PUT') Object.assign(db.policy, b)
    return db.policy
  }
  if (page === 'signals') return method === 'GET' ? { signals: db.signals } : ingest(db, b, audit(db))
  if (page === 'proposals') {
    if (!code) return { proposals: db.proposals }
    const proposal = db.proposals.find((p) => p.id === Number(code))
    if (!proposal) throw Error('Proposal not found.')
    if (action === 'trace') return { traces: db.traces.filter((t) => t.proposal_id === proposal.id) }
    return decide(db, proposal, action, b)
  }
  if (page === 'receipts') return receipt(db, b)
  if (page === 'connectors') {
    if (code === 'config') {
      if (method === 'PUT') {
        const { connector_type, zoho_org_id, zoho_base_url, outbound_webhook_url } = b
        Object.assign(db.config, {
          connector_type,
          zoho_org_id,
          zoho_base_url,
          outbound_webhook_url,
          inbound_webhook_path: '/demo/webhooks/erp/preview/' + connector_type,
        })
      }
      return db.config
    }
    if (action === 'csv') return csv(db, b.csv_text)
    if (action === 'zoho')
      return {
        connector: 'zoho_sandbox',
        pulled_open_pos: db.orders.filter(open).length,
        pulled_items: db.skus.length,
        sample_po: db.orders[0],
        sample_item: db.skus[0],
      }
  }
  if (page === 'auth' && code === 'members') {
    if (method === 'GET') return { members: db.members }
    if (db.members.some((m) => m.email === b.email)) throw Error('Member already exists.')
    const member = { id: id(db.members), email: b.email, full_name: b.full_name, role: b.role }
    db.members.push(member)
    return member
  }
  if (page === 'auth' && code === 'api-keys') {
    if (method === 'GET') return { api_keys: db.api_keys }
    if (method === 'DELETE') {
      db.api_keys.find((k) => k.id === Number(action)).is_revoked = true
      return {}
    }
    const secret = 'demo_only_' + crypto.randomUUID()
    db.api_keys.push({
      name: b.name,
      role: b.role,
      id: id(db.api_keys),
      key_prefix: secret.slice(0, 16),
      is_revoked: false,
    })
    return { api_key: secret, notice: 'Sample only. This key has no access to any service.' }
  }
  throw Error('This action is unavailable in the local demo.')
}

// A fresh object per request keeps failed edits atomic and avoids mutating React snapshots.
export async function demoApi(path, method = 'GET', body = {}) {
  if (body.attachment_base64) {
    const bytes = Uint8Array.from(atob(body.attachment_base64), (c) => c.charCodeAt(0))
    const text = /\.pdf$/i.test(body.attachment_filename)
      ? await readPdf(bytes)
      : new TextDecoder().decode(bytes)
    body = { ...body, attachment_text: text }
  }
  const stored = sessionStorage.getItem(key)
  const db = stored ? JSON.parse(stored) : initial()
  const result = route(db, path, method, body)
  if (method !== 'GET') db.edited = true
  if (!stored || method !== 'GET') sessionStorage.setItem(key, JSON.stringify(db))
  if (result?.conflict)
    throw Object.assign(Error(result.conflict.message), { status: 409, detail: result.conflict })
  return result
}
demoApi.demo = true

async function readPdf(data) {
  const [pdf, { default: worker }] = await Promise.all([
    import('pdfjs-dist'),
    import('pdfjs-dist/build/pdf.worker.min.mjs?url'),
  ])
  pdf.GlobalWorkerOptions.workerSrc = worker
  const task = pdf.getDocument({ data, isEvalSupported: false, useWorkerFetch: false })
  try {
    const doc = await task.promise
    const lines = []
    for (let i = 1; i <= doc.numPages; i++) {
      const page = await doc.getPage(i)
      const { items } = await page.getTextContent()
      lines.push(items.map((item) => item.str).join(' '))
    }
    if (!lines.join('').trim()) throw Error('No selectable text found. Paste the supplier update instead.')
    return lines.join('\n')
  } finally {
    await task.destroy()
  }
}
