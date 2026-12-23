import { localActionsOnly } from './shared'
import DateTimePicker from './DateTimePicker'
import React, { useState } from 'react'
import {
  AlertTriangle,
  ArrowUpRight,
  Building2,
  Copy,
  FileUp,
  GitFork,
  PackagePlus,
  Pencil,
  Plus,
  Radio,
  RefreshCw,
  ShieldCheck,
  Trash2,
  Truck,
  Warehouse,
  X,
} from 'lucide-react'
import { useApi, Badge, Modal, Money, useData } from './shared'
import './operations.css'
import { useWalkthrough } from './Walkthrough'
import Dropdown, { StatusFilter } from './Dropdown'

const statuses = ['open', 'confirmed', 'in_transit', 'delayed', 'delivered', 'cancelled']
const colors = ['#487158', '#b36135', '#ae884e', '#7d8871', '#7a4838']
const entity = {
  orders: {
    label: 'purchase order',
    key: 'po_number',
    icon: Truck,
    fields: [
      ['po_number', 'PO number', 'text', '', { minLength: 2, maxLength: 64 }],
      ['sku', 'SKU', 'text', '', { maxLength: 64 }],
      ['supplier_code', 'Supplier code', 'text', '', { maxLength: 64 }],
      ['target_warehouse', 'Target warehouse', 'text', 'WH-A'],
      ['shipping_mode', 'Shipping mode', 'text', 'Standard Class', { maxLength: 64 }],
      ['quantity', 'Ordered quantity', 'number', 1, { min: 1 }],
      ['unit_price', 'Unit price (USD)', 'number', 20, { min: 0.000001, step: 'any' }],
      ['scheduled_days', 'Scheduled lead time (days)', 'number', 10, { min: 1, max: 365 }],
      ['eta_days_from_now', 'ETA from today (days)', 'number', 7, { min: -60, max: 365 }],
      ['status', 'Status', 'select', 'open', { options: statuses }],
      ['order_placed_at', 'Placed at (local time)', 'datetime-local', '', { required: false }],
    ],
  },
  skus: {
    label: 'SKU',
    key: 'sku',
    icon: Warehouse,
    fields: [
      ['sku', 'SKU', 'text', '', { maxLength: 64 }],
      ['name', 'Name', 'text', '', { maxLength: 200 }],
      ['category', 'Category', 'text', 'General', { maxLength: 100 }],
      ['primary_supplier_code', 'Primary supplier code', 'text', '', { maxLength: 64 }],
      ['current_stock', 'Current stock', 'number', 0, { min: 0 }],
      ['reorder_point', 'Reorder point', 'number', 50, { min: 0 }],
      ['unit_cost', 'Unit cost (USD)', 'number', 20, { min: 0.000001, step: 'any' }],
      [
        'stockout_cost_per_unit',
        'Stockout cost per unit (USD)',
        'number',
        55,
        { min: 0.000001, step: 'any' },
      ],
      ['daily_demand', 'Daily demand', 'number', 8, { min: 0, step: 'any' }],
    ],
  },
  suppliers: {
    label: 'supplier',
    key: 'supplier_code',
    icon: Building2,
    fields: [
      ['supplier_code', 'Supplier code', 'text', '', { maxLength: 64 }],
      ['name', 'Name', 'text', '', { maxLength: 200 }],
      ['country', 'Country', 'text', '', { maxLength: 100 }],
      ['contact_email', 'Contact email', 'email', '', { required: false }],
      ['quoted_lead_time_days', 'Quoted lead time (days)', 'number', 10, { min: 1, max: 365 }],
    ],
  },
}
const policyFields = [
  ['auto_execute_enabled', 'Enable eligible automatic actions', 'checkbox', false],
  [
    'max_auto_transfer_cost_usd',
    'Maximum automatic transfer cost (USD)',
    'number',
    0,
    { min: 0, step: 'any' },
  ],
  ['max_auto_transfer_units', 'Maximum automatic transfer quantity', 'number', 0, { min: 0 }],
  [
    'min_signal_confidence',
    'Minimum signal confidence (0–1)',
    'number',
    0.5,
    { min: 0.5, max: 0.99, step: 'any' },
  ],
  [
    'min_data_health_score',
    'Minimum data health score (0–100)',
    'number',
    0,
    { min: 0, max: 100, step: 'any' },
  ],
  ['budget_cap_usd', 'Budget cap (USD)', 'number', 100, { min: 100, step: 'any' }],
]
const backupFields = [
  ['supplier_id', 'Supplier code', 'text', ''],
  ['unit_cost_delta', 'Unit cost delta (USD)', 'number', 3.5, { step: 'any' }],
  ['moq', 'Minimum order quantity', 'number', 50, { min: 0 }],
  ['max_qty', 'Maximum quantity', 'number', 300, { min: 0 }],
  ['lead_time_days', 'Lead time (days)', 'number', 6, { min: 0, step: 'any' }],
]
const canWrite = (role) => role === 'owner' || role === 'buyer'
const pretty = (value) => String(value ?? '').replaceAll('_', ' ')
const number = (value, digits = 2) =>
  value == null ? '—' : Number(value).toLocaleString(undefined, { maximumFractionDigits: digits })
const percentage = (value) => (value == null ? '—' : number(value * 100, 1) + '%')
const timestamp = (value) => (value ? new Date(value).toLocaleString() : '—')
const problem = (error) => (error instanceof Error ? error.message : String(error))

function initial(fields, record = {}) {
  return Object.fromEntries(
    fields.map(([name, , type, fallback]) => [
      name,
      type === 'datetime-local' ? localInput(record[name]) : (record[name] ?? fallback),
    ]),
  )
}

function localInput(value) {
  if (!value) return ''
  const date = new Date(value)
  return new Date(date.getTime() - date.getTimezoneOffset() * 60000).toISOString().slice(0, 16)
}

function payload(fields, draft) {
  return Object.fromEntries(
    fields.flatMap(([name, , type, , options]) => {
      const value = draft[name]
      if (type === 'datetime-local') return value ? [[name, new Date(value).toISOString()]] : []
      if (type === 'number') return [[name, Number(value)]]
      if (type === 'checkbox') return [[name, Boolean(value)]]
      return options?.omitBlank && !String(value).trim() ? [] : [[name, String(value).trim()]]
    }),
  )
}

function Fields({ fields, values, setValues, disabled = false, immutable, lists = {} }) {
  return (
    <div className="ops-fields">
      {fields.map(([name, title, type, , config = {}]) => {
        const { options, omitBlank, required = true, ...attributes } = config
        const set = (value) => setValues({ ...values, [name]: value })
        return (
          <label key={name} className={type === 'checkbox' ? 'ops-check' : undefined}>
            {type === 'checkbox' ? (
              <>
                <input
                  name={name}
                  type="checkbox"
                  disabled={disabled}
                  checked={!!values[name]}
                  onChange={(event) => set(event.target.checked)}
                />{' '}
                {title}
              </>
            ) : (
              <>
                <span>{title}</span>
                {type === 'datetime-local' ? (
                  <DateTimePicker
                    label={title}
                    name={name}
                    value={values[name]}
                    onChange={set}
                    disabled={disabled}
                  />
                ) : type === 'select' ? (
                  <Dropdown
                    name={name}
                    label={title}
                    disabled={disabled}
                    value={values[name]}
                    onChange={set}
                    options={options.map((option) =>
                      Array.isArray(option)
                        ? { value: option[0], label: option[1] }
                        : {
                            value: option,
                            label: pretty(option).replace(/^./, (c) => c.toUpperCase()),
                            status: name === 'status',
                          },
                    )}
                  />
                ) : lists[name] ? (
                  <Dropdown
                    editable
                    options={lists[name]}
                    name={name}
                    label={title}
                    value={values[name] ?? ''}
                    onChange={set}
                    disabled={disabled || immutable === name}
                    required={required}
                    {...attributes}
                  />
                ) : (
                  <input
                    name={name}
                    type={type}
                    value={values[name] ?? ''}
                    onChange={(event) => set(event.target.value)}
                    disabled={disabled || immutable === name}
                    required={required}

                    {...attributes}
                  />
                )}
              </>
            )}
          </label>
        )
      })}
    </div>
  )
}

function Feedback({ loading, error }) {
  return (
    <>
      {loading && (
        <p className="muted" role="status">
          Loading…
        </p>
      )}
      {error && (
        <p className="error" role="alert">
          {problem(error)}
        </p>
      )}
    </>
  )
}

function Empty({ icon: Icon = PackagePlus, children }) {
  return (
    <div className="ops-empty">
      <Icon size={22} aria-hidden="true" />
      <p>{children}</p>
    </div>
  )
}

function Table({ columns, children }) {
  return (
    <div className="table-wrap">
      <table>
        <thead>
          <tr>
            {columns.map((title) => (
              <th key={title}>{title}</th>
            ))}
          </tr>
        </thead>
        <tbody>{children}</tbody>
      </table>
    </div>
  )
}

function Section({ title, description, action, children, className = '' }) {
  return (
    <section className={'panel ops-panel ' + className}>
      <div className="ops-section-head">
        <div>
          <h2>{title}</h2>
          {description && <p className="muted">{description}</p>}
        </div>
        {action}
      </div>
      {children}
    </section>
  )
}

function Stat({ label, children }) {
  return (
    <div className="ops-stat">
      <span className="muted">{label}</span>
      <strong>{children}</strong>
    </div>
  )
}

function CopyButton({ value, label = 'Copy' }) {
  const [state, setState] = useState('')
  async function copy() {
    try {
      await navigator.clipboard.writeText(value)
      setState('Copied')
    } catch {
      setState('Select the text to copy')
    }
  }
  return (
    <button type="button" onClick={copy}>
      <Copy size={14} /> {state || label}
    </button>
  )
}

function OrderingProgress({ order }) {
  return (
    <div className="ops-progress">
      <span>
        {number(order.received_quantity, 0)} / {number(order.quantity, 0)} received
      </span>
      <progress
        max={Math.max(1, order.quantity)}
        value={Math.min(order.quantity, order.received_quantity ?? 0)}
        aria-label={'Receipt progress for ' + order.po_number}
      />
      <small className="muted">{number(order.remaining_quantity, 0)} remaining</small>
    </div>
  )
}

function WarehouseBalances({ balances, currentStock }) {
  const items = Object.entries(balances || {})
  if (!items.length) return <p className="muted">No warehouse balances recorded.</p>
  const allocated = items.reduce((sum, [, quantity]) => sum + Math.max(0, Number(quantity)), 0)
  const denominator = Math.max(allocated, currentStock, 1)
  return (
    <>
      <div
        className="ops-stacked"
        role="img"
        aria-label={'Warehouse stock: ' + items.map(([name, qty]) => name + ' ' + qty).join(', ')}
      >
        {items.map(([name, qty], i) => (
          <span
            key={name}
            title={name + ' · ' + qty}
            style={{
              width: (Math.max(0, qty) / denominator) * 100 + '%',
              background: colors[i % colors.length],
            }}
          />
        ))}
      </div>
      <div className="ops-legend">
        {items.map(([name, qty], i) => (
          <span key={name}>
            <i style={{ background: colors[i % colors.length] }} />
            {name} <strong>{number(qty, 0)}</strong>
          </span>
        ))}
        {currentStock > allocated && (
          <span>
            <i />
            Unallocated <strong>{number(currentStock - allocated, 0)}</strong>
          </span>
        )}
      </div>
    </>
  )
}

function SupplierWarnings({ supplier, issues }) {
  const warnings = issues.filter(
    (issue) =>
      issue.entity_id === supplier.supplier_code &&
      ['SUPPLIER_DRIFT', 'STALE_LEAD_TIME'].includes(issue.code),
  )
  return (
    <div className="ops-tags">
      {warnings.map((issue) => (
        <span key={issue.code} title={issue.message} className="ops-warn">
          <AlertTriangle size={13} /> {issue.code === 'SUPPLIER_DRIFT' ? 'Delay drift' : 'Stale lead time'}
        </span>
      ))}
      {supplier.cusum_stat >= 4.5 && !warnings.some((issue) => issue.code === 'SUPPLIER_DRIFT') && (
        <span className="ops-warn">
          <AlertTriangle size={13} /> Delay drift
        </span>
      )}
      {supplier.rejections_count >= 2 && (
        <span className="ops-warn">
          <AlertTriangle size={13} /> {supplier.rejections_count} proposal rejections
        </span>
      )}
    </div>
  )
}

function RecordDetail({ page, record, issues, onClose }) {
  const details = entity[page]
  return (
    <Modal title={record[details.key]} onClose={onClose}>
      <div className="stack ops-details">
        {page === 'orders' && (
          <>
            <Badge value={record.status} />
            <OrderingProgress order={record} />
            <dl className="ops-dl">
              <div>
                <dt>SKU</dt>
                <dd>{record.sku}</dd>
              </div>
              <div>
                <dt>Supplier</dt>
                <dd>{record.supplier_code}</dd>
              </div>
              <div>
                <dt>Warehouse</dt>
                <dd>{record.target_warehouse}</dd>
              </div>
              <div>
                <dt>Shipping mode</dt>
                <dd>{record.shipping_mode}</dd>
              </div>
              <div>
                <dt>Unit price</dt>
                <dd>
                  <Money value={record.unit_price} />
                </dd>
              </div>
              <div>
                <dt>Scheduled lead time</dt>
                <dd>{record.scheduled_days} days</dd>
              </div>
              <div>
                <dt>ETA from today</dt>
                <dd>{record.eta_days_from_now} days</dd>
              </div>
              <div>
                <dt>Placed at</dt>
                <dd>{timestamp(record.order_placed_at)}</dd>
              </div>
            </dl>
            <h3>Point-in-time forecast</h3>
            <dl className="ops-dl">
              <div>
                <dt>Raw Q90 delay (days)</dt>
                <dd>{number(record.predicted_raw_q90_delay)}</dd>
              </div>
              <div>
                <dt>Conformal margin (days)</dt>
                <dd>{number(record.predicted_conformal_margin)}</dd>
              </div>
              <div>
                <dt>Issued P90 bound (days)</dt>
                <dd>{number(record.predicted_p90_bound)}</dd>
              </div>
              <div>
                <dt>Current conformal P90 delay (days)</dt>
                <dd>{number(record.conformal_p90_delay)}</dd>
              </div>
              <div>
                <dt>Late probability</dt>
                <dd>{percentage(record.late_probability)}</dd>
              </div>
              <div>
                <dt>Model version</dt>
                <dd>{record.forecast_model_version || '—'}</dd>
              </div>
              <div>
                <dt>Feature schema</dt>
                <dd>{record.forecast_schema_version || '—'}</dd>
              </div>
              <div>
                <dt>Forecast scored at</dt>
                <dd>{timestamp(record.forecast_predicted_at)}</dd>
              </div>
            </dl>
          </>
        )}
        {page === 'skus' && (
          <>
            <h3>{record.name}</h3>
            <dl className="ops-dl">
              <div>
                <dt>Category</dt>
                <dd>{record.category}</dd>
              </div>
              <div>
                <dt>Primary supplier</dt>
                <dd>{record.primary_supplier_code}</dd>
              </div>
              <div>
                <dt>Reorder point</dt>
                <dd>{record.reorder_point}</dd>
              </div>
              <div>
                <dt>Current stock</dt>
                <dd>{record.current_stock}</dd>
              </div>
              <div>
                <dt>Unit cost</dt>
                <dd>
                  <Money value={record.unit_cost} />
                </dd>
              </div>
              <div>
                <dt>Stockout cost per unit</dt>
                <dd>
                  <Money value={record.stockout_cost_per_unit} />
                </dd>
              </div>
              <div>
                <dt>Daily demand</dt>
                <dd>{number(record.daily_demand)}</dd>
              </div>
            </dl>
            <h3>Warehouse balances</h3>
            <WarehouseBalances balances={record.warehouse_balances} currentStock={record.current_stock} />
            <h3>Backup suppliers</h3>
            {record.backup_suppliers?.length ? (
              <Table columns={['Supplier', 'Unit cost delta', 'MOQ', 'Max qty', 'Lead time']}>
                {record.backup_suppliers.map((supplier, index) => (
                  <tr key={index}>
                    <td>{supplier.supplier_id}</td>
                    <td>
                      <Money value={supplier.unit_cost_delta} />
                    </td>
                    <td>{supplier.moq}</td>
                    <td>{supplier.max_qty}</td>
                    <td>{supplier.lead_time_days} days</td>
                  </tr>
                ))}
              </Table>
            ) : (
              <p className="muted">No backup suppliers configured.</p>
            )}
          </>
        )}
        {page === 'suppliers' && (
          <>
            <h3>{record.name}</h3>
            <SupplierWarnings supplier={record} issues={issues} />
            <dl className="ops-dl">
              <div>
                <dt>Country</dt>
                <dd>{record.country}</dd>
              </div>
              <div>
                <dt>Contact email</dt>
                <dd>{record.contact_email || '—'}</dd>
              </div>
              <div>
                <dt>Quoted lead time</dt>
                <dd>{record.quoted_lead_time_days} days</dd>
              </div>
              <div>
                <dt>Observed late rate</dt>
                <dd>{percentage(record.observed_late_rate)}</dd>
              </div>
              <div>
                <dt>Observed mean delay</dt>
                <dd>{number(record.observed_mean_delay)} days</dd>
              </div>
              <div>
                <dt>ACI alpha</dt>
                <dd>{number(record.aci_alpha_t, 4)}</dd>
              </div>
              <div>
                <dt>CUSUM statistic</dt>
                <dd>{number(record.cusum_stat)}</dd>
              </div>
              <div>
                <dt>Proposal rejections</dt>
                <dd>{record.rejections_count}</dd>
              </div>
            </dl>
          </>
        )}
      </div>
    </Modal>
  )
}

function EditRecord({ page, record, onClose, onSaved }) {
  const api = useApi()
  const details = entity[page]
  const [draft, setDraft] = useState(() => initial(details.fields, record))
  const [warehouses, setWarehouses] = useState(() => Object.entries(record.warehouse_balances || {}))
  const [backups, setBackups] = useState(() =>
    (record.backup_suppliers || []).map((backup) => ({ ...backup, ...initial(backupFields, backup) })),
  )
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const references = useData(page !== 'suppliers' ? '/v1/suppliers' : null)
  const skus = useData(page === 'orders' ? '/v1/skus' : null)
  const editing = Boolean(record[details.key])
  async function save(event) {
    event.preventDefault()
    setBusy(true)
    setError('')
    try {
      const body = payload(details.fields, draft)
      if (page === 'skus') {
        const names = warehouses.map(([name]) => name.trim())
        if (names.some((name) => !name) || new Set(names).size !== names.length) {
          throw new Error('Enter a distinct code for each warehouse.')
        }
        body.warehouse_balances = Object.fromEntries(
          warehouses.map(([name, qty]) => [name.trim(), Number(qty)]),
        )
        body.backup_suppliers = backups.map((backup) => ({ ...backup, ...payload(backupFields, backup) }))
        if (body.backup_suppliers.some((backup) => backup.max_qty < backup.moq)) {
          throw new Error(
            'Each backup supplier’s maximum quantity must be at least its minimum order quantity.',
          )
        }
      }
      const url = '/v1/' + page + (editing ? '/' + encodeURIComponent(record[details.key]) : '')
      await api(url, editing ? 'PUT' : 'POST', body)
      onSaved()
    } catch (err) {
      setError(problem(err))
    } finally {
      setBusy(false)
    }
  }
  function setWarehouse(index, field, value) {
    setWarehouses(
      warehouses.map((row, i) => (i === index ? row.map((entry, j) => (j === field ? value : entry)) : row)),
    )
  }
  const suppliers = (references.data?.suppliers || []).map((item) => ({
    value: item.supplier_code,
    label: item.supplier_code,
    detail: item.name,
  }))
  const lists = {
    ...(page !== 'suppliers' ? { supplier_code: suppliers, primary_supplier_code: suppliers } : {}),
    ...(page === 'orders'
      ? {
          sku: (skus.data?.skus || []).map((item) => ({
            value: item.sku,
            label: item.sku,
            detail: item.name,
          })),
        }
      : {}),
  }
  return (
    <Modal title={(editing ? 'Edit ' : 'Add ') + details.label} onClose={onClose}>
      <form className="stack ops-form" onSubmit={save}>
        <Fields
          fields={details.fields}
          values={draft}
          setValues={setDraft}
          immutable={editing ? details.key : undefined}
          lists={lists}
        />

        {page === 'skus' && (
          <>
            <div className="ops-section-head">
              <h3>Warehouse balances</h3>
              <button type="button" onClick={() => setWarehouses([...warehouses, ['', 0]])}>
                <Plus size={14} /> Warehouse
              </button>
            </div>
            {warehouses.map(([name, qty], index) => (
              <div key={index} className="ops-entry">
                <label>
                  Warehouse code
                  <input
                    required
                    value={name}
                    onChange={(event) => setWarehouse(index, 0, event.target.value)}
                  />
                </label>
                <label>
                  Quantity
                  <input
                    required
                    type="number"
                    min={0}
                    value={qty}
                    onChange={(event) => setWarehouse(index, 1, event.target.value)}
                  />
                </label>
                <button
                  type="button"
                  aria-label={'Remove warehouse ' + (index + 1)}
                  onClick={() => setWarehouses(warehouses.filter((_, i) => i !== index))}
                >
                  <X size={14} />
                </button>
              </div>
            ))}
            <div className="ops-section-head">
              <h3>Backup suppliers</h3>
              <button type="button" onClick={() => setBackups([...backups, initial(backupFields)])}>
                <Plus size={14} /> Backup
              </button>
            </div>
            {backups.map((backup, index) => (
              <div key={index} className="ops-subpanel stack">
                <Fields
                  fields={backupFields}
                  values={backup}
                  setValues={(value) => setBackups(backups.map((item, i) => (i === index ? value : item)))}
                  lists={{ supplier_id: suppliers }}
                />
                <div>
                  <button type="button" onClick={() => setBackups(backups.filter((_, i) => i !== index))}>
                    <X size={14} /> Remove backup
                  </button>
                </div>
              </div>
            ))}
          </>
        )}
        <Feedback error={error} />
        <div className="ops-actions">
          <button type="button" onClick={onClose}>
            Cancel
          </button>
          <button className="primary" disabled={busy}>
            {busy ? 'Saving…' : 'Save ' + details.label}
          </button>
        </div>
      </form>
    </Modal>
  )
}

function RemoveRecord({ path, title, children, onClose, onRemoved, label = 'Delete' }) {
  const api = useApi()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  async function remove() {
    setBusy(true)
    setError('')
    try {
      await api(path, 'DELETE')
      onRemoved()
    } catch (err) {
      setError(problem(err))
    } finally {
      setBusy(false)
    }
  }
  return (
    <Modal title={title} onClose={onClose}>
      <div className="stack">
        <p>{children}</p>
        <Feedback error={error} />
        <div className="ops-actions">
          <button onClick={onClose}>Cancel</button>
          <button className="danger" onClick={remove} disabled={busy}>
            {busy ? 'Working…' : label}
          </button>
        </div>
      </div>
    </Modal>
  )
}

function Inventory({ page, role, refresh }) {
  const [filter, setFilter] = useState('')
  const [lowOnly, setLowOnly] = useState(false)
  const [dialog, setDialog] = useState(null)
  const query = page === 'skus' && lowOnly ? '?low_stock=true' : ''
  const { data, loading, error, reload } = useData('/v1/' + page + query, refresh)
  const audit = useData(page === 'suppliers' ? '/v1/audit/master-data' : null, refresh)
  const issues = audit.data?.issues || []
  const allRows = data?.[page] || []
  const rows = page === 'orders' && filter ? allRows.filter((order) => order.status === filter) : allRows
  const details = entity[page]
  const titles = { orders: 'Purchase orders', skus: 'SKU inventory', suppliers: 'Suppliers' }
  const headers = {
    orders: ['PO number', 'SKU / Supplier', 'Status', 'Receipt progress', 'ETA', 'P90 delay', 'Actions'],
    skus: ['SKU', 'Stock / Reorder point', 'Warehouse balances', 'Unit cost', 'Backups', 'Actions'],
    suppliers: ['Supplier', 'Country', 'Quoted lead time', 'Observed late rate', 'CUSUM', 'Actions'],
  }
  const close = () => setDialog(null)
  const reloadRecords = () => {
    close()
    reload()
    if (page === 'suppliers') audit.reload()
  }
  const add = canWrite(role) && (
    <button
      className="primary"
      aria-label={'Add ' + details.label}
      title={'Add ' + details.label}
      onClick={() => setDialog({ kind: 'edit', record: {} })}
    >
      <Plus size={16} />
      Add {details.label}
    </button>
  )
  const orders = page === 'orders'
  return (
    <Section
      className={orders ? 'orders-panel' : ''}
      title={
        orders ? (
          <>
            {titles[page]}{' '}
            <span aria-live="polite">
              {rows.length} {rows.length === 1 ? 'order' : 'orders'}
            </span>
          </>
        ) : (
          titles[page]
        )
      }
      action={
        orders ? (
          <div className="order-controls">
            <StatusFilter
              label="Order status"
              rows={allRows}
              statuses={statuses}
              value={filter}
              onChange={setFilter}
            />
            {add}
          </div>
        ) : (
          add
        )
      }
    >
      {page === 'skus' && (
        <div className="ops-toolbar">
          <label className="ops-check">
            <input type="checkbox" checked={lowOnly} onChange={(event) => setLowOnly(event.target.checked)} />{' '}
            Low stock only
          </label>
          {data && (
            <span className="muted">
              {data.count} {page}
            </span>
          )}
        </div>
      )}
      <Feedback loading={loading} error={error || audit.error} />
      {rows.length ? (
        <Table columns={headers[page]}>
          {rows.map((row) => (
            <tr key={row.id ?? row[details.key]}>
              <td>
                <button className="ops-text-button" onClick={() => setDialog({ kind: 'view', record: row })}>
                  {row[details.key]}
                </button>
                {page !== 'orders' && <div>{row.name}</div>}
                {page === 'suppliers' && <SupplierWarnings supplier={row} issues={issues} />}
              </td>
              {page === 'orders' && (
                <>
                  <td>
                    {row.sku}
                    <small className="ops-secondary muted">{row.supplier_code}</small>
                  </td>
                  <td>
                    <Badge value={row.status} />
                  </td>
                  <td>
                    <OrderingProgress order={row} />
                  </td>
                  <td>{number(row.eta_days_from_now)} days</td>
                  <td>{number(row.predicted_p90_bound ?? row.conformal_p90_delay)} days</td>
                </>
              )}
              {page === 'skus' && (
                <>
                  <td>
                    {row.current_stock} / {row.reorder_point}
                    {row.current_stock <= row.reorder_point && (
                      <small className="ops-secondary ops-warn">Low stock</small>
                    )}
                  </td>
                  <td>
                    <WarehouseBalances balances={row.warehouse_balances} currentStock={row.current_stock} />
                  </td>
                  <td>
                    <Money value={row.unit_cost} />
                  </td>
                  <td>{row.backup_suppliers?.length ?? 0}</td>
                </>
              )}
              {page === 'suppliers' && (
                <>
                  <td>{row.country}</td>
                  <td>{row.quoted_lead_time_days} days</td>
                  <td>{percentage(row.observed_late_rate)}</td>
                  <td>{number(row.cusum_stat)}</td>
                </>
              )}
              <td>
                <div className="ops-row-buttons">
                  <button
                    onClick={() => setDialog({ kind: 'view', record: row })}
                    aria-label={'View ' + row[details.key]}
                  >
                    <ArrowUpRight size={15} />
                  </button>
                  {canWrite(role) && (
                    <button
                      onClick={() => setDialog({ kind: 'edit', record: row })}
                      aria-label={'Edit ' + row[details.key]}
                    >
                      <Pencil size={15} />
                    </button>
                  )}
                  {role === 'owner' && page !== 'orders' && (
                    <button
                      onClick={() => setDialog({ kind: 'remove', record: row })}
                      aria-label={'Delete ' + row[details.key]}
                    >
                      <Trash2 size={15} />
                    </button>
                  )}
                </div>
              </td>
            </tr>
          ))}
        </Table>
      ) : (
        !loading &&
        !error && (
          <Empty icon={details.icon}>
            {query || filter
              ? 'No records match the selected filter.'
              : 'No ' + titles[page].toLowerCase() + ' yet.'}
          </Empty>
        )
      )}
      {dialog?.kind === 'edit' && (
        <EditRecord page={page} record={dialog.record} onClose={close} onSaved={reloadRecords} />
      )}
      {dialog?.kind === 'view' && (
        <RecordDetail page={page} record={dialog.record} issues={issues} onClose={close} />
      )}
      {dialog?.kind === 'remove' && (
        <RemoveRecord
          title={'Delete ' + dialog.record[details.key] + '?'}
          path={'/v1/' + page + '/' + encodeURIComponent(dialog.record[details.key])}
          onClose={close}
          onRemoved={reloadRecords}
        >
          Delete this {details.label} from the workspace?
        </RemoveRecord>
      )}
    </Section>
  )
}

function BlastGraph({ report, skus }) {
  const skuMap = Object.fromEntries(skus.map((item) => [item.sku, item]))
  const groups = [
    ...(report.trigger_type === 'country' ? [{ type: 'Country', names: [report.trigger_id] }] : []),
    { type: 'Supplier', names: report.affected_suppliers },
    { type: 'SKU', names: report.affected_skus },
    { type: 'Warehouse', names: report.affected_warehouses },
  ]
  const spacing = 206
  const width = groups.length * spacing
  const height = Math.max(170, ...groups.map((group) => group.names.length * 46 + 58))
  const typeIndex = Object.fromEntries(groups.map((group, index) => [group.type, index]))
  const nodes = new Map(
    groups.flatMap((group, column) =>
      group.names.map((name, index) => [
        group.type + ':' + name,
        {
          group,
          column,
          name,
          x: column * spacing + 12,
          y: (height - group.names.length * 46) / 2 + index * 46,
        },
      ]),
    ),
  )
  const edges = [
    ...(report.trigger_type === 'country'
      ? report.affected_suppliers.map((name) => ['Country:' + report.trigger_id, 'Supplier:' + name])
      : []),
    ...report.affected_skus.flatMap((code) =>
      skuMap[code]
        ? [
            ['Supplier:' + skuMap[code].primary_supplier_code, 'SKU:' + code],
            ...Object.entries(skuMap[code].warehouse_balances || {})
              .filter(([, qty]) => qty >= 0)
              .map(([warehouse]) => ['SKU:' + code, 'Warehouse:' + warehouse]),
          ]
        : [],
    ),
  ]
  return (
    <div className="ops-network-scroll" tabIndex={0} aria-label="Scrollable supply-chain dependency graph">
      <svg
        className="ops-network"
        viewBox={'0 0 ' + width + ' ' + height}
        width={width}
        height={height}
        role="img"
        aria-label={'Dependency network for ' + report.trigger_id}
      >
        <title>Dependency network for {report.trigger_id}</title>
        {groups.map((group) => (
          <text
            className="ops-network-heading"
            key={group.type}
            x={typeIndex[group.type] * spacing + 12}
            y={18}
          >
            {group.type}
          </text>
        ))}
        {edges.map(([from, to]) => {
          const a = nodes.get(from),
            b = nodes.get(to)
          if (!a || !b) return null
          return (
            <path
              key={from + '>' + to}
              d={
                'M' +
                (a.x + 156) +
                ',' +
                (a.y + 18) +
                ' C' +
                (a.x + 182) +
                ',' +
                (a.y + 18) +
                ' ' +
                (b.x - 26) +
                ',' +
                (b.y + 18) +
                ' ' +
                b.x +
                ',' +
                (b.y + 18)
              }
            />
          )
        })}
        {[...nodes].map(([key, node]) => (
          <g key={key} transform={'translate(' + node.x + ' ' + node.y + ')'}>
            <title>{node.group.type + ' · ' + node.name}</title>
            <rect
              width="156"
              height="36"
              rx="7"
              className={
                node.group.type === 'SKU' && report.single_sourced_skus.includes(node.name)
                  ? 'ops-node-warning'
                  : ''
              }
            />
            <circle cx="11" cy="18" r="2.5" fill={colors[node.column]} />
            <text x="21" y="22">
              {node.name.length > 19 ? node.name.slice(0, 18) + '…' : node.name}
            </text>
          </g>
        ))}
      </svg>
    </div>
  )
}

function Risk({ refresh }) {
  const [mode, setMode] = useState('supplier_code')
  const [trigger, setTrigger] = useState('')
  const [query, setQuery] = useState('')
  const audit = useData('/v1/audit/master-data', refresh)
  const suppliers = useData('/v1/suppliers', refresh)
  const skus = useData('/v1/skus', refresh)
  const blast = useData(query ? '/v1/graph/blast-radius?' + query : null, refresh)
  const report = blast.data
  const options =
    mode === 'country'
      ? [...new Set(suppliers.data?.suppliers.map((item) => item.country) || [])]
          .sort()
          .map((country) => [country, country])
      : (suppliers.data?.suppliers || []).map((item) => [
          item.supplier_code,
          item.supplier_code + ' · ' + item.name,
        ])
  return (
    <div className="stack">
      <Section title="Master-data audit">
        <Feedback error={audit.error} loading={audit.loading} />
        {audit.data && (
          <>
            <div className="ops-audit">
              <div
                className="ops-gauge"
                style={{ '--ops-score': audit.data.score + '%' }}
                role="img"
                aria-label={'Health score: ' + audit.data.score + ' out of 100'}
              >
                <div>
                  <strong>{number(audit.data.score, 1)}</strong>
                  <small>/ 100</small>
                </div>
              </div>
              <div>
                <h3>
                  {audit.data.safe_for_autonomy
                    ? 'Data health supports autonomy'
                    : 'Data health blocks autonomy'}
                </h3>
                <p className="muted">
                  {audit.data.issue_count} {audit.data.issue_count === 1 ? 'issue' : 'issues'} found
                </p>
              </div>
            </div>
            {!!audit.data.issues.length && (
              <div className="ops-issue-list">
                {audit.data.issues.map((issue, index) => (
                  <article className="ops-subpanel" key={index}>
                    <div className="ops-section-head">
                      <strong>{issue.entity_id}</strong>
                      <Badge value={issue.severity} />
                    </div>
                    <small className="muted">{pretty(issue.code)}</small>
                    <p>{issue.message}</p>
                  </article>
                ))}
              </div>
            )}
          </>
        )}
      </Section>
      <Section
        title="Disruption blast radius"
        description="Trace primary supplier dependencies through affected SKUs and warehouses."
      >
        <form
          className="ops-toolbar"
          onSubmit={(event) => {
            event.preventDefault()
            const next = mode + '=' + encodeURIComponent(trigger)
            if (next === query) blast.reload()
            else setQuery(next)
          }}
        >
          <label>
            Disruption source
            <Dropdown
              label="Disruption source"
              value={mode}
              onChange={(value) => {
                setMode(value)
                setTrigger('')
              }}
              options={[
                { value: 'supplier_code', label: 'Supplier' },
                { value: 'country', label: 'Country' },
              ]}
            />
          </label>
          <label>
            {mode === 'country' ? 'Country' : 'Supplier'}
            <Dropdown
              label={mode === 'country' ? 'Country' : 'Supplier'}
              aria-required="true"
              value={trigger}
              onChange={setTrigger}
              options={[
                { value: '', label: mode === 'country' ? 'Select a country' : 'Select a supplier' },
                ...options.map(([value, label]) => ({ value, label })),
              ]}
            />
          </label>
          <button className="primary" disabled={!trigger || blast.loading}>
            <GitFork size={15} /> Analyze
          </button>
        </form>
        <Feedback
          error={blast.error || suppliers.error || skus.error}
          loading={blast.loading || suppliers.loading || skus.loading}
        />
        {!query && (
          <Empty icon={GitFork}>
            {options.length
              ? 'Choose a disruption source to see its dependencies.'
              : 'Add a supplier to analyze disruption exposure.'}
          </Empty>
        )}
        {report && (
          <div className="stack">
            <h3>{report.trigger_id} disruption</h3>
            <div className="ops-stats">
              <Stat label="Daily exposure">
                <Money value={report.daily_revenue_at_risk_usd} />
              </Stat>
              <Stat label="7-day exposure">
                <Money value={report.seven_day_exposure_usd} />
              </Stat>
              <Stat label="Average concentration (HHI)">{number(report.avg_concentration_hhi, 3)}</Stat>
              <Stat label="Affected suppliers / SKUs / warehouses">
                {report.affected_suppliers.length} / {report.affected_skus.length} /{' '}
                {report.affected_warehouses.length}
              </Stat>
            </div>
            <BlastGraph report={report} skus={skus.data?.skus || []} />
            <p className="muted">
              Single-sourced SKUs <strong>{report.single_sourced_skus.join(', ') || 'None'}</strong>
            </p>
          </div>
        )}
      </Section>
    </div>
  )
}

const receiptFields = [
  ['po_number', 'PO number', 'text', ''],
  ['quantity_received', 'Quantity received', 'number', 1, { min: 1 }],
  ['actual_lead_days', 'Actual lead time (days)', 'number', 10, { min: 0.000001, step: 'any' }],
  ['realized_stockout_cost_usd', 'Realized stockout cost (USD)', 'number', 0, { min: 0, step: 'any' }],
  ['received_at', 'Received at (local time)', 'datetime-local', '', { required: false }],
  ['receipt_idempotency_key', 'Receipt idempotency key', 'text', '', { maxLength: 128 }],
  ['is_final_receipt', 'Mark this as the final receipt', 'checkbox', false],
]

function receiptDraft() {
  const bytes = globalThis.crypto.getRandomValues(new Uint8Array(16))
  bytes[6] = (bytes[6] & 15) | 64
  bytes[8] = (bytes[8] & 63) | 128
  const hex = Array.from(bytes, (byte) => byte.toString(16).padStart(2, '0')).join('')
  const key = [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join(
    '-',
  )
  return initial(receiptFields, { receipt_idempotency_key: key })
}

function ReceiptResult({ result }) {
  const aci = result.aci_update || {}
  const drift = result.cusum_drift
  return (
    <Section
      title={result.idempotent_replay ? 'Receipt already recorded' : 'Receipt recorded'}
      action={<Badge value={result.po_status} />}
    >
      <div className="stack">
        <div className="ops-stats">
          <Stat label={'Receipt #' + result.receipt_id}>{result.po_number}</Stat>
          {result.received_quantity != null && (
            <Stat label="Received / Ordered">
              {result.received_quantity} / {result.ordered_quantity}
            </Stat>
          )}
          <Stat label="Learning feedback">{result.feedback_closed ? 'Closed' : 'Awaiting completion'}</Stat>
          {result.aggregated_actual_lead_days != null && (
            <Stat label="Weighted lead time">{number(result.aggregated_actual_lead_days)} days</Stat>
          )}
        </div>
        {!result.idempotent_replay && (
          <div className="ops-issue-list">
            <article className="ops-subpanel">
              <h3>Adaptive conformal inference (ACI)</h3>
              {Object.keys(aci).length ? (
                <dl className="ops-dl">
                  <div>
                    <dt>Issued bound</dt>
                    <dd>{number(aci.bound_used)} days</dd>
                  </div>
                  <div>
                    <dt>Raw Q90</dt>
                    <dd>{number(aci.base_upper_pred)} days</dd>
                  </div>
                  <div>
                    <dt>Residual</dt>
                    <dd>{number(aci.residual_score)} days</dd>
                  </div>
                  <div>
                    <dt>Coverage</dt>
                    <dd>{aci.missed ? 'Missed' : 'Covered'}</dd>
                  </div>
                  <div>
                    <dt>New alpha</dt>
                    <dd>{number(aci.new_alpha_t, 4)}</dd>
                  </div>
                  <div>
                    <dt>New margin</dt>
                    <dd>{number(aci.new_margin, 4)} days</dd>
                  </div>
                </dl>
              ) : (
                <p className="muted">No ACI update for this receipt.</p>
              )}
            </article>
            <article className="ops-subpanel">
              <h3>Supplier drift (CUSUM)</h3>
              {drift ? (
                <dl className="ops-dl">
                  <div>
                    <dt>Alarm</dt>
                    <dd>{drift.alarm ? 'Triggered' : 'Clear'}</dd>
                  </div>
                  <div>
                    <dt>Statistic</dt>
                    <dd>{number(drift.cusum_stat)}</dd>
                  </div>
                  <div>
                    <dt>Threshold</dt>
                    <dd>{number(drift.threshold)}</dd>
                  </div>
                  <div>
                    <dt>Mean delay</dt>
                    <dd>{number(drift.observed_mean_delay)} days</dd>
                  </div>
                </dl>
              ) : (
                <p className="muted">No drift update for this receipt.</p>
              )}
            </article>
            <article className="ops-subpanel">
              <h3>LinUCB reward</h3>
              <p>
                {result.bandit_reward_closed ? 'Reward recorded.' : 'No reward recorded for this receipt.'}
              </p>
            </article>
          </div>
        )}
      </div>
    </Section>
  )
}

function Receipts({ role, refresh }) {
  const tour = useWalkthrough()
  const api = useApi()
  const orders = useData('/v1/orders', refresh)
  const [draft, setDraft] = useState(() =>
    api.demo
      ? {
          ...receiptDraft(),
          po_number: new URLSearchParams(location.search).get('po') || 'PO-2026-0891',
          quantity_received: tour?.step === 'receipt' && tour.received ? 100 - tour.received : 40,
        }
      : receiptDraft(),
  )
  const [result, setResult] = useState(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const selected = orders.data?.orders.find((order) => order.po_number === draft.po_number)
  async function submit(event) {
    event.preventDefault()
    setBusy(true)
    setError('')
    try {
      const response = await api('/v1/receipts/record', 'POST', payload(receiptFields, draft))
      setResult(response)
      tour?.recorded(response)
      if (api.demo && !response.feedback_closed)
        setDraft({
          ...receiptDraft(),
          po_number: draft.po_number,
          quantity_received: response.ordered_quantity - response.received_quantity,
        })
      orders.reload()
    } catch (err) {
      setError(problem(err))
    } finally {
      setBusy(false)
    }
  }
  return (
    <div className="stack">
      <Section
        title="Record a receipt"
        description="Leadlock aggregates partial receipts and updates learning when the order is complete."
      >
        {canWrite(role) ? (
          <form className="stack ops-form" onSubmit={submit}>
            <Fields
              fields={receiptFields}
              values={draft}
              setValues={setDraft}
              lists={{
                po_number: (orders.data?.orders || []).map((order) => ({
                  value: order.po_number,
                  label: order.po_number,
                  detail: order.sku,
                })),
              }}
            />

            {selected && (
              <div className="ops-context">
                <Badge value={selected.status} />
                <OrderingProgress order={selected} />
              </div>
            )}
            <Feedback error={error || orders.error} />
            <div className="ops-actions">
              <button
                type="button"
                onClick={() => {
                  setDraft(receiptDraft())
                  setResult(null)
                  setError('')
                }}
                disabled={busy}
              >
                New receipt key and form
              </button>
              <button data-walk="receipt" className="primary" disabled={busy}>
                <PackagePlus size={15} /> {busy ? 'Recording…' : 'Record receipt'}
              </button>
            </div>
          </form>
        ) : (
          <Empty icon={PackagePlus}>Buyers and owners can record receipts.</Empty>
        )}
      </Section>
      {result && <ReceiptResult result={result} />}
      {api.demo && result && !result.feedback_closed && (
        <p className="notice">
          The remaining quantity and a new receipt key are ready above. Record the next delivery to close this
          order.
        </p>
      )}
      <Section title="Order receipt progress">
        <Feedback loading={orders.loading} error={orders.error} />
        {orders.data?.orders.length ? (
          <Table columns={['PO number', 'SKU', 'Status', 'Receipt progress']}>
            {orders.data.orders.map((order) => (
              <tr key={order.id}>
                <td>
                  {canWrite(role) ? (
                    <button
                      className="ops-text-button"
                      onClick={() => setDraft({ ...receiptDraft(), po_number: order.po_number })}
                    >
                      {order.po_number}
                    </button>
                  ) : (
                    order.po_number
                  )}
                </td>
                <td>{order.sku}</td>
                <td>
                  <Badge value={order.status} />
                </td>
                <td>
                  <OrderingProgress order={order} />
                </td>
              </tr>
            ))}
          </Table>
        ) : (
          !orders.loading && !orders.error && <Empty icon={Truck}>No orders to receive.</Empty>
        )}
      </Section>
    </div>
  )
}

function PolicyForm({ data, role, onSaved }) {
  const api = useApi()
  const [draft, setDraft] = useState(() => initial(policyFields, data))
  const [error, setError] = useState('')
  const [saved, setSaved] = useState(false)
  const [busy, setBusy] = useState(false)
  async function save(event) {
    event.preventDefault()
    setBusy(true)
    setError('')
    setSaved(false)
    try {
      await api('/v1/policy', 'PUT', payload(policyFields, draft))
      setSaved(true)
      onSaved()
    } catch (err) {
      setError(problem(err))
    } finally {
      setBusy(false)
    }
  }
  return (
    <form className="stack ops-form" onSubmit={save}>
      <Fields
        fields={policyFields}
        values={draft}
        setValues={(value) => {
          setDraft(value)
          setSaved(false)
        }}
        disabled={role !== 'owner'}
      />
      <Feedback error={error} />
      {role === 'owner' && (
        <div className="ops-actions">
          {saved && (
            <span className="notice" role="status">
              Policy saved.
            </span>
          )}
          <button className="primary" disabled={busy}>
            {busy ? 'Saving…' : 'Save policy'}
          </button>
        </div>
      )}
    </form>
  )
}

function Policy({ role, refresh }) {
  const { data, error, loading, reload } = useData('/v1/policy', refresh)
  const summary = data?.bandit_summary
  const pulls = summary?.pulls || []
  const maxPulls = Math.max(1, ...pulls)
  return (
    <div className="stack">
      <Section
        title="Autonomy policy"
        description={
          role === 'owner'
            ? 'Set the execution limits and data thresholds for automatic actions.'
            : 'Workspace owners can change automatic execution limits.'
        }
      >
        <Feedback error={error} loading={loading} />
        {data && <PolicyForm data={data} role={role} onSaved={reload} />}
      </Section>
      <Section
        title="LinUCB strategy pulls"
        description="Strategy selection counts from the workspace’s contextual bandit."
      >
        {summary && (
          <>
            <div className="ops-stats">
              <Stat label="Reward updates">{summary.total_updates}</Stat>
              <Stat label="Recent mean reward">{number(summary.recent_mean_reward, 4)}</Stat>
            </div>
            <div className="ops-bar-chart" aria-label="Strategy selection counts">
              {['Lean', 'Balanced', 'Guarded', 'Conservative'].map((name, index) => (
                <div key={name}>
                  <span>{name}</span>
                  <div className="ops-bar-track">
                    <i
                      style={{
                        width: ((pulls[index] || 0) / maxPulls) * 100 + '%',
                        background: colors[index],
                      }}
                    />
                  </div>
                  <strong>{pulls[index] ?? 0}</strong>
                </div>
              ))}
            </div>
          </>
        )}
      </Section>
    </div>
  )
}

const connectorFields = [
  [
    'connector_type',
    'Connector type',
    'select',
    'standalone_csv',
    {
      options: [
        ['standalone_csv', 'Standalone CSV'],
        ['zoho_inventory', 'Zoho Inventory'],
        ['generic_webhook', 'Generic webhook'],
      ],
    },
  ],
  ['zoho_org_id', 'Zoho organization ID', 'text', '', { required: false }],
  ['zoho_base_url', 'Zoho base URL', 'url', '', { required: false }],
  [
    'zoho_access_token',
    'New Zoho access token',
    'password',
    '',
    { required: false, omitBlank: true, autoComplete: 'new-password' },
  ],
  ['outbound_webhook_url', 'Outbound webhook URL', 'url', '', { required: false }],
  [
    'webhook_signing_secret',
    'New webhook signing secret',
    'password',
    '',
    { required: false, omitBlank: true, minLength: 8, autoComplete: 'new-password' },
  ],
  ['is_live_mode', 'Enable zoho_live', 'checkbox', false],
]
const webhookHeaders =
  'Content-Type: application/json\nX-Leadlock-Signature: <hex HMAC-SHA256 signature of raw body>\nX-Idempotency-Key: <stable event ID>'

function ConnectorConfig({ data, onSaved }) {
  const api = useApi()
  const [draft, setDraft] = useState(() => initial(connectorFields, data))
  const [error, setError] = useState('')
  const [saved, setSaved] = useState(false)
  const [busy, setBusy] = useState(false)
  async function save(event) {
    event.preventDefault()
    setBusy(true)
    setError('')
    setSaved(false)
    try {
      const next = await api('/v1/connectors/config', 'PUT', payload(connectorFields, draft))
      setDraft(initial(connectorFields, next))
      setSaved(true)
      onSaved()
    } catch (err) {
      setError(problem(err))
    } finally {
      setBusy(false)
    }
  }
  return (
    <form className="stack ops-form" onSubmit={save}>
      <Fields
        fields={
          api.demo
            ? connectorFields.filter(
                ([key]) => !['zoho_access_token', 'webhook_signing_secret', 'is_live_mode'].includes(key),
              )
            : localActionsOnly
              ? connectorFields.filter(
                  ([key]) => !['zoho_access_token', 'is_live_mode', 'outbound_webhook_url'].includes(key),
                )
              : connectorFields
        }
        values={draft}
        setValues={(value) => {
          setDraft(value)
          setSaved(false)
        }}
      />
      {api.demo ? (
        <p>Sandbox only. No secrets or external requests are used.</p>
      ) : (
        <p className="muted">
          {localActionsOnly
            ? 'Only local actions and sandbox sync are enabled on this host. '
            : 'Zoho token ' + (data.has_zoho_access_token ? 'configured' : 'missing') + ' · '}{' '}
          Webhook secret {data.has_webhook_signing_secret ? 'configured' : 'missing'}. Leave secret fields
          blank to keep their current values.
        </p>
      )}{' '}
      {draft.is_live_mode && (
        <p className="ops-callout">
          <AlertTriangle size={17} /> zoho_live connects to your configured Zoho organization and can write to
          its real inventory. zoho_sandbox uses mock data.
        </p>
      )}
      <Feedback error={error} />
      <div className="ops-actions">
        {saved && (
          <span className="notice" role="status">
            Configuration saved.
          </span>
        )}
        <button className="primary" disabled={busy}>
          {busy ? 'Saving…' : 'Save configuration'}
        </button>
      </div>
    </form>
  )
}

function CsvImport() {
  const api = useApi()
  const [csv, setCsv] = useState('')
  const [fileName, setFileName] = useState('')
  const [dragging, setDragging] = useState(false)
  const [busy, setBusy] = useState(false)
  const [response, setResponse] = useState(null)
  const [error, setError] = useState('')
  async function read(file) {
    if (!file) return
    setError('')
    setResponse(null)
    try {
      setCsv(await file.text())
      setFileName(file.name)
    } catch (err) {
      setError(problem(err))
    }
  }
  async function submit(event) {
    event.preventDefault()
    setError('')
    setResponse(null)
    setBusy(true)
    try {
      setResponse(await api('/v1/connectors/sync/csv', 'POST', { csv_text: csv }))
    } catch (err) {
      setError(problem(err))
    } finally {
      setBusy(false)
    }
  }
  return (
    <Section title="Inventory CSV import" description="Import or update workspace SKUs by code.">
      <form className="stack ops-form" onSubmit={submit}>
        <label
          className={'ops-drop' + (dragging ? ' is-dragging' : '')}
          onDragOver={(event) => {
            event.preventDefault()
            setDragging(true)
          }}
          onDragLeave={() => setDragging(false)}
          onDrop={(event) => {
            event.preventDefault()
            setDragging(false)
            if (!busy) read(event.dataTransfer.files[0])
          }}
        >
          <FileUp size={20} /> <span>{fileName || 'Drop a CSV or choose a file'}</span>
          <input
            type="file"
            accept=".csv,text/csv"
            disabled={busy}
            onChange={(event) => {
              read(event.target.files[0])
              event.target.value = ''
            }}
          />
        </label>
        <label>
          CSV data
          <textarea
            rows={4}
            value={csv}
            onChange={(event) => {
              setCsv(event.target.value)
              setFileName('')
              setResponse(null)
            }}
            placeholder="sku,name,current_stock,unit_cost,daily_demand,reorder_point"
            required
          />
        </label>
        <Feedback error={error} />
        {response && (
          <p className="notice" role="status">
            {response.synced_skus} {response.synced_skus === 1 ? 'SKU' : 'SKUs'} synced.
          </p>
        )}
        <div className="ops-actions">
          <button className="primary" disabled={busy || !csv.trim()}>
            {busy ? 'Importing…' : 'Import CSV'}
          </button>
        </div>
      </form>
    </Section>
  )
}

function ZohoSync() {
  const api = useApi()
  const [mode, setMode] = useState('zoho_sandbox')
  const [busy, setBusy] = useState(false)
  const [response, setResponse] = useState(null)
  const [error, setError] = useState('')
  async function sync(event) {
    event.preventDefault()
    setError('')
    setResponse(null)
    setBusy(true)
    try {
      setResponse(await api('/v1/connectors/sync/zoho?live=' + (mode === 'zoho_live'), 'POST'))
    } catch (err) {
      setError(problem(err))
    } finally {
      setBusy(false)
    }
  }
  return (
    <Section title="Zoho Inventory sync" description="Pull open purchase orders and warehouse balances.">
      <form className="stack ops-form" onSubmit={sync}>
        <div className="ops-toolbar">
          <label>
            Connection mode
            <Dropdown
              label="Connection mode"
              value={mode}
              disabled={busy}
              onChange={(value) => {
                setMode(value)
                setResponse(null)
                setError('')
              }}
              options={[
                { value: 'zoho_sandbox', label: 'zoho_sandbox' },
                { value: 'zoho_live', label: 'zoho_live', disabled: api.demo || localActionsOnly },
              ]}
            />
          </label>
          <button disabled={busy} className={mode === 'zoho_live' ? 'danger' : 'primary'}>
            <RefreshCw size={15} /> {busy ? 'Pulling…' : 'Pull ' + mode}
          </button>
        </div>
        {mode === 'zoho_live' && (
          <p className="ops-callout">
            <AlertTriangle size={17} /> Live sync reads purchase orders and inventory from the real Zoho
            organization. It requires workspace credentials and live mode.
          </p>
        )}
        <Feedback error={error} />
        {response && (
          <>
            <div className="ops-stats">
              <Stat label="Connection">{response.connector}</Stat>
              <Stat label="Open orders">{response.pulled_open_pos}</Stat>
              <Stat label="Warehouse items">{response.pulled_items}</Stat>
            </div>
            {(response.sample_po || response.sample_item) && (
              <details>
                <summary>Sample records</summary>
                <pre>
                  {JSON.stringify(
                    { purchase_order: response.sample_po, item: response.sample_item },
                    null,
                    2,
                  )}
                </pre>
              </details>
            )}
          </>
        )}
      </form>
    </Section>
  )
}

function Connectors({ role, refresh }) {
  const config = useData(role === 'owner' ? '/v1/connectors/config' : null, refresh)
  return (
    <div className="stack">
      {role === 'owner' && (
        <Section title="Connector configuration">
          <Feedback loading={config.loading} error={config.error} />
          {config.data && <ConnectorConfig data={config.data} onSaved={config.reload} />}
        </Section>
      )}
      {canWrite(role) && (
        <div className="ops-split">
          <CsvImport />
          <ZohoSync />
        </div>
      )}
      {role === 'owner' && config.data && (
        <Section
          title="Inbound ERP webhook"
          description="Send purchase_order_upsert, stock_adjustment, or purchase_receive events."
        >
          <div className="stack">
            <div className="ops-copyline">
              <code>{config.data.inbound_webhook_path}</code>
              <CopyButton value={config.data.inbound_webhook_path} label="Copy path" />
            </div>
            <div className="ops-copyline">
              <pre>{webhookHeaders}</pre>
              <CopyButton value={webhookHeaders} label="Copy headers" />
            </div>
          </div>
        </Section>
      )}
      {!canWrite(role) && (
        <Section title="ERP connectors">
          <Empty icon={Radio}>Buyers and owners can run connector imports and syncs.</Empty>
        </Section>
      )}
    </div>
  )
}

const roleField = ['role', 'Role', 'select', 'buyer', { options: ['owner', 'buyer', 'viewer'] }]
const memberFields = [
  ['full_name', 'Full name', 'text', '', { maxLength: 120 }],
  ['email', 'Email address', 'email', '', { minLength: 5 }],
  ['password', 'Initial password', 'password', '', { minLength: 8, autoComplete: 'new-password' }],
  roleField,
]
const keyFields = [['name', 'Key name', 'text', '', { maxLength: 100 }], roleField]

function TeamForm({ kind, onClose, onSaved }) {
  const api = useApi()
  const isMember = kind === 'member'
  const fields = isMember ? memberFields.filter(([key]) => !api.demo || key !== 'password') : keyFields
  const [draft, setDraft] = useState(() => initial(fields))
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  async function save(event) {
    event.preventDefault()
    setBusy(true)
    setError('')
    try {
      const body = payload(fields, draft)
      if (isMember) body.password = draft.password
      const result = await api('/v1/auth/' + (isMember ? 'members' : 'api-keys'), 'POST', body)
      onSaved(result)
    } catch (err) {
      setError(problem(err))
    } finally {
      setBusy(false)
    }
  }
  const title = isMember ? 'Add workspace member' : 'Generate API key'
  return (
    <Modal title={title} onClose={onClose}>
      <form className="stack ops-form" onSubmit={save}>
        <Fields fields={fields} values={draft} setValues={setDraft} />
        <Feedback error={error} />
        <div className="ops-actions">
          <button type="button" onClick={onClose}>
            Cancel
          </button>
          <button className="primary" disabled={busy}>
            {busy ? 'Saving…' : title}
          </button>
        </div>
      </form>
    </Modal>
  )
}

function Team({ role, refresh }) {
  const owner = role === 'owner'
  const members = useData(owner ? '/v1/auth/members' : null, refresh)
  const keys = useData(owner ? '/v1/auth/api-keys' : null, refresh)
  const [dialog, setDialog] = useState(null)
  const close = () => setDialog(null)
  if (!owner)
    return (
      <Section title="Team and API keys">
        <Empty icon={ShieldCheck}>Workspace owners manage members and API keys.</Empty>
      </Section>
    )
  return (
    <div className="stack">
      <Section
        title="Workspace members"
        action={
          <button className="primary" onClick={() => setDialog({ kind: 'member' })}>
            <Plus size={15} /> Add member
          </button>
        }
      >
        <Feedback loading={members.loading} error={members.error} />
        {members.data?.members.length ? (
          <Table columns={['Name', 'Email', 'Role']}>
            {members.data.members.map((member) => (
              <tr key={member.id}>
                <td>{member.full_name || '—'}</td>
                <td>{member.email}</td>
                <td>
                  <Badge value={member.role} />
                </td>
              </tr>
            ))}
          </Table>
        ) : (
          !members.loading && !members.error && <Empty icon={Building2}>No workspace members.</Empty>
        )}
      </Section>
      <Section
        title="Scoped API keys"
        description="Keys inherit their assigned workspace role."
        action={
          <button className="primary" onClick={() => setDialog({ kind: 'key' })}>
            <Plus size={15} /> Generate key
          </button>
        }
      >
        <Feedback loading={keys.loading} error={keys.error} />
        {keys.data?.api_keys.length ? (
          <Table columns={['Name', 'Prefix', 'Role', 'Status', 'Last used', 'Action']}>
            {keys.data.api_keys.map((key) => (
              <tr key={key.id}>
                <td>{key.name}</td>
                <td>
                  <code>{key.key_prefix}</code>
                </td>
                <td>
                  <Badge value={key.role} />
                </td>
                <td>
                  <Badge value={key.is_revoked ? 'revoked' : 'active'} />
                </td>
                <td>{key.last_used_at ? timestamp(key.last_used_at) : 'Never'}</td>
                <td>
                  {!key.is_revoked && (
                    <button className="danger" onClick={() => setDialog({ kind: 'revoke', key })}>
                      Revoke
                    </button>
                  )}
                </td>
              </tr>
            ))}
          </Table>
        ) : (
          !keys.loading && !keys.error && <Empty icon={ShieldCheck}>No API keys generated.</Empty>
        )}
      </Section>
      {dialog?.kind === 'member' && (
        <TeamForm
          kind="member"
          onClose={close}
          onSaved={() => {
            close()
            members.reload()
          }}
        />
      )}
      {dialog?.kind === 'key' && (
        <TeamForm
          kind="key"
          onClose={close}
          onSaved={(key) => {
            setDialog({ kind: 'secret', key })
            keys.reload()
          }}
        />
      )}
      {dialog?.kind === 'secret' && (
        <Modal title="Copy your new API key" onClose={close}>
          <div className="stack">
            <p>{dialog.key.notice}</p>
            <div className="ops-copyline">
              <code>{dialog.key.api_key}</code>
              <CopyButton value={dialog.key.api_key} label="Copy key" />
            </div>
            <div className="ops-actions">
              <button className="primary" onClick={close}>
                Done
              </button>
            </div>
          </div>
        </Modal>
      )}
      {dialog?.kind === 'revoke' && (
        <RemoveRecord
          title={'Revoke ' + dialog.key.name + '?'}
          path={'/v1/auth/api-keys/' + dialog.key.id}
          onClose={close}
          onRemoved={() => {
            close()
            keys.reload()
          }}
          label="Revoke"
        >
          Requests using this key will lose access immediately.
        </RemoveRecord>
      )}
    </div>
  )
}

export default function Operations({ page, role, refresh }) {
  const views = { risk: Risk, receipts: Receipts, policy: Policy, connectors: Connectors, team: Team }
  const View = entity[page] ? Inventory : views[page]
  return View ? (
    <div className="ops">
      <View key={page} page={page} role={role} refresh={refresh} />
    </div>
  ) : null
}
