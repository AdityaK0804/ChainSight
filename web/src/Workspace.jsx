import { BASE } from './shared'
import { StatusFilter } from './Dropdown'
import { useEffect, useState } from 'react'
import {
  Activity,
  ArrowDownRight,
  ArrowRight,
  Box,
  Building2,
  ChartNoAxesCombined,
  ChevronRight,
  CircleCheck,
  ClipboardCheck,
  ClipboardList,
  Clock3,
  Copy,
  Cpu,
  Database,
  FlaskConical,
  Inbox,
  LayoutDashboard,
  LogOut,
  Mail,
  Menu,
  Network,
  Plug,
  ScanLine,
  ShieldCheck,
  TriangleAlert,
  Upload,
  UsersRound,
  Workflow,
  X,
} from 'lucide-react'
import { api, Badge, Brand, getToken, Link, Money, navigate, setToken, ThemeButton, useData } from './shared'
import Decisions from './Decisions'
import Operations from './Operations'
import './workspace.css'
import './tower.css'
import { Walkthrough, WalkthroughProvider, useWalkthrough } from './Walkthrough'
import { WorkspaceClient } from './shared'
import { demoApi, resetDemo, exampleSummary } from './demoApi'
import Dispatch from './Dispatch'

const groups = [
  ['Overview', [['dashboard', 'Control Tower', LayoutDashboard]]],
  [
    'Decision Engine',
    [
      ['signals', 'Inbox Triage', Inbox],
      ['proposals', 'Decision Queue', ClipboardCheck],
    ],
  ],
  [
    'Operations Mirror',
    [
      ['orders', 'Purchase Orders', ClipboardList],
      ['skus', 'SKUs & Warehouses', Box],
      ['suppliers', 'Suppliers', Building2],
    ],
  ],
  [
    'Intelligence & Safety',
    [
      ['risk', 'Risk & Blast Radius', Network],
      ['receipts', 'Receipts & Learning', Activity],
    ],
  ],
  [
    'Governance',
    [
      ['policy', 'Autonomy Policy', ShieldCheck],
      ['connectors', 'ERP Connectors', Plug],
      ['team', 'Team & API Keys', UsersRound],
    ],
  ],
]

const metrics = [
  ['Open POs', 'open_pos', ClipboardList, 'In the operations mirror', 'orders', 'cyan'],
  ['Low-stock SKUs', 'low_stock_skus', Box, 'At or below reorder point', 'skus', 'amber'],
  ['Pending approvals', 'pending_approvals', Clock3, 'Waiting in the decision queue', 'proposals', 'amber'],
  ['Blocked proposals', 'blocked_proposals', ShieldCheck, 'Stopped by policy or critic', 'proposals', 'rose'],
  [
    'Projected savings',
    'projected_savings_usd',
    ChartNoAxesCombined,
    'Across approved and auto-executed proposals',
    'proposals',
    'green',
  ],
  [
    'Master data health',
    'master_data_health_score',
    Activity,
    'Checked by the autonomy audit',
    'risk',
    'cyan',
  ],
]

const arms = [
  ['Lean', 0.65],
  ['Balanced', 1.0],
  ['Guarded', 1.3],
  ['Conservative', 1.65],
]
const previewData = exampleSummary()
const integer = new Intl.NumberFormat()
const decimal = new Intl.NumberFormat(undefined, { maximumFractionDigits: 2 })
const kpiSavings = new Intl.NumberFormat('en-US', {
  style: 'currency',
  currency: 'USD',
  notation: 'compact',
  maximumFractionDigits: 2,
})
const exactSavings = new Intl.NumberFormat('en-US', {
  style: 'currency',
  currency: 'USD',
})
const dynamicEnvironment = import.meta.env.VITE_DYNAMIC_ENVIRONMENT_ID?.trim()
let dynamicClient
let dynamicOperation

function message(error) {
  const detail = error?.detail
  if (typeof detail === 'string' && detail) return detail
  if (Array.isArray(detail)) return detail.map((item) => item.msg).join('. ')
  return error?.message || (typeof error === 'string' ? error : 'The request could not be completed.')
}

async function dynamicSdk() {
  const sdk = await import('@dynamic-labs-sdk/client')
  dynamicClient ??= sdk.createDynamicClient({
    environmentId: dynamicEnvironment,
  })
  await sdk.waitForClientInitialized()
  return sdk
}

function resumeGoogleLogin() {
  dynamicOperation ??= (async () => {
    const sdk = await dynamicSdk()
    const url = new URL(window.location.href)
    try {
      if (!(await sdk.detectSocialRedirectUrl({ url })))
        throw new Error('Google sign-in did not return an active session.')
      const user = await sdk.completeSocialRedirect({ url })
      if (!user || !dynamicClient.token) throw new Error('Google sign-in did not return an active session.')
      return dynamicClient.token
    } finally {
      sdk.clearSocialRedirectParams({
        expectedState: url.searchParams.get('dynamicOauthState'),
      })
    }
  })().finally(() => {
    dynamicOperation = undefined
  })
  return dynamicOperation
}

function GoogleMark() {
  return (
    <svg aria-hidden="true" width="17" height="17" viewBox="0 0 48 48">
      <path
        fill="currentColor"
        d="M24 9.5c3.54 0 6.71 1.22 9.2 3.6l6.85-6.85C35.9 2.38 30.47 0 24 0 14.62 0 6.51 5.38 2.56 13.22l7.98 6.19C12.43 13.72 17.74 9.5 24 9.5Z"
      />
      <path
        fill="currentColor"
        d="M46.98 24.55c0-1.57-.15-3.09-.38-4.55H24v9.02h12.94c-.58 2.97-2.26 5.48-4.79 7.18l7.73 6C44.37 38.04 46.98 31.91 46.98 24.55Z"
      />
      <path
        fill="currentColor"
        d="M10.53 28.59A14.44 14.44 0 0 1 9.75 24c0-1.59.27-3.13.77-4.59l-7.98-6.19A23.9 23.9 0 0 0 0 24a23.9 23.9 0 0 0 2.56 10.78l7.97-6.19Z"
      />
      <path
        fill="currentColor"
        d="M24 48c6.47 0 11.92-2.13 15.88-5.8l-7.73-6c-2.15 1.45-4.92 2.3-8.15 2.3-6.26 0-11.57-4.22-13.47-9.91l-7.97 6.19C6.51 42.62 14.62 48 24 48Z"
      />
    </svg>
  )
}

const sampleSupplierEmail = {
  sender: 'dispatch@supplier.example',
  subject: 'Shipment update for PO-2026-0891',
  body: 'We can ship 40 of the 100 units this Friday. The remaining 60 units are delayed by 14 days. The unit price has changed from $28.50 to $30.00.',
}

function AuthEmailPreview() {
  const [copyStatus, setCopyStatus] = useState('')

  async function copySample() {
    const { sender, subject, body } = sampleSupplierEmail
    try {
      await navigator.clipboard.writeText(`From: ${sender}\nSubject: ${subject}\n\n${body}`)
      setCopyStatus('Sample copied.')
    } catch {
      setCopyStatus('Copy unavailable. You can select the email text manually.')
    }
  }

  return (
    <aside className="ws-auth-preview" aria-labelledby="ws-auth-preview-title">
      <div className="ws-auth-preview-body">
        <h2 id="ws-auth-preview-title">What a supplier email can tell you</h2>
        <p>Leadlock extracts shipment changes and puts them in front of your team for review.</p>
        <article className="ws-auth-email" aria-label="Sample supplier email">
          <div className="ws-auth-email-head">
            <span className="ws-auth-mail-icon">
              <Mail size={17} />
            </span>
            <div>
              <h3>{sampleSupplierEmail.subject}</h3>
              <span>{sampleSupplierEmail.sender}</span>
            </div>
          </div>
          <p>{sampleSupplierEmail.body}</p>
          <dl>
            <div>
              <dt>Shipping Friday</dt>
              <dd>40 / 100 units</dd>
            </div>
            <div>
              <dt>Remaining shipment</dt>
              <dd>+14 days</dd>
            </div>
            <div>
              <dt>Unit price</dt>
              <dd>$28.50 → $30.00</dd>
            </div>
          </dl>
        </article>
        <div className="ws-auth-preview-actions">
          <button type="button" onClick={copySample}>
            <Copy size={15} />
            Copy sample email
          </button>
          <Link to="/preview">
            Preview the dashboard <ArrowRight size={15} />
          </Link>
        </div>
        <p className="ws-auth-copy-status" role="status">
          {copyStatus}
        </p>
      </div>
    </aside>
  )
}

function Auth({ page, health }) {
  const signup = page === 'signup'
  const google = Boolean(health?.dynamic_xyz_configured && dynamicEnvironment)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState('')
  const [waking, setWaking] = useState(false)
  useEffect(() => {
    if (busy !== 'form') {
      setWaking(false)
      return
    }
    const timer = setTimeout(() => setWaking(true), 4000)
    return () => clearTimeout(timer)
  }, [busy])

  useEffect(() => {
    const query = new URLSearchParams(window.location.search)
    if (!google || !query.has('dynamicOauthState') || !query.has('dynamicOauthCode')) return
    let active = true
    setBusy('google')
    resumeGoogleLogin()
      .then(async (token) => {
        if (!active || !token) return
        setToken(token)
        await api('/v1/auth/me')
        if (active) navigate('/dashboard')
      })
      .catch((error) => {
        if (!active) return
        setToken('')
        setError(message(error))
      })
      .finally(() => {
        if (active) setBusy('')
      })
    return () => {
      active = false
    }
  }, [google])

  async function submit(event) {
    event.preventDefault()
    const body = Object.fromEntries(new FormData(event.currentTarget))
    body.email = body.email.trim()
    if (signup) {
      body.full_name = body.full_name.trim()
      body.workspace_name = body.workspace_name.trim()
      if (!body.full_name || !body.workspace_name) {
        setError('Enter your full name and workspace name.')
        return
      }
    }
    setError('')
    setBusy('form')
    try {
      const result = await api(signup ? '/v1/auth/signup' : '/v1/auth/login', 'POST', body)
      setToken(result.access_token)
      navigate('/dashboard')
    } catch (error) {
      setError(message(error))
    } finally {
      setBusy('')
    }
  }

  async function signInWithGoogle() {
    setError('')
    setBusy('google')
    try {
      const sdk = await dynamicSdk()
      await sdk.signInWithSocialRedirect({
        provider: 'google',
        redirectUrl: `${window.location.origin}/login`,
      })
    } catch (error) {
      setError(message(error))
      setBusy('')
    }
  }

  return (
    <div className="ws-auth">
      <header className="ws-auth-header">
        <Brand />
      </header>
      <main className="ws-auth-main">
        <div className="ws-auth-side">
          <section className="ws-auth-card">
            <div className="ws-auth-tabs" aria-label="Authentication">
              <Link to="/login" className={signup ? '' : 'active'} aria-current={signup ? undefined : 'page'}>
                Sign in
              </Link>
              <Link
                to="/signup"
                className={signup ? 'active' : ''}
                aria-current={signup ? 'page' : undefined}
              >
                Create workspace
              </Link>
            </div>
            <h1>{signup ? 'Create your workspace' : 'Welcome back'}</h1>
            <p className="muted">
              {signup ? 'Set up Leadlock for your procurement team.' : 'Sign in to your Leadlock workspace.'}
            </p>
            <form onSubmit={submit} className="ws-auth-form">
              {signup && (
                <label>
                  Full name
                  <input
                    name="full_name"
                    autoComplete="name"
                    placeholder="Jordan Lee"
                    required
                    maxLength={120}
                  />
                </label>
              )}
              {signup && (
                <label>
                  Workspace name
                  <input
                    name="workspace_name"
                    autoComplete="organization"
                    placeholder="Acme Procurement"
                    required
                    maxLength={120}
                  />
                </label>
              )}
              <label>
                Work email
                <input
                  name="email"
                  type="email"
                  autoComplete="email"
                  placeholder="you@company.com"
                  required
                />
              </label>
              <label>
                Password
                <input
                  name="password"
                  type="password"
                  placeholder={signup ? 'At least 8 characters' : 'Enter your password'}
                  autoComplete={signup ? 'new-password' : 'current-password'}
                  minLength={signup ? 8 : undefined}
                  required
                />
              </label>
              {error && (
                <div className="error" role="alert">
                  {error}
                </div>
              )}
              <button className="primary ws-auth-submit" disabled={Boolean(busy)}>
                {busy === 'form' ? 'Please wait…' : signup ? 'Create workspace' : 'Sign in with email'}
                <ArrowRight size={17} />
              </button>
              {waking && (
                <p role="status" className="muted">
                  The server may be waking up after inactivity. This can take about a minute. Please keep this
                  tab open.
                </p>
              )}
            </form>
            <div className="ws-auth-divider">
              <span>or</span>
            </div>
            <button
              type="button"
              className="ws-google"
              onClick={signInWithGoogle}
              disabled={!google || Boolean(busy)}
              aria-describedby="ws-auth-google-description"
            >
              <GoogleMark />
              {busy === 'google' ? 'Connecting to Google…' : 'Continue with Google'}
            </button>
            <p className="ws-auth-google-note" id="ws-auth-google-description">
              {google
                ? 'Google sign-in is powered by Dynamic.'
                : 'Google sign-in is unavailable here. Use email or preview the dashboard.'}
            </p>
          </section>
        </div>
        <AuthEmailPreview />
      </main>
    </div>
  )
}

function SystemStatus({ health, error }) {
  const [open, setOpen] = useState(false)
  const ready = health?.status === 'ready' && health.db_connected && !error
  return (
    <div className="ws-status">
      <button
        type="button"
        className="ws-status-button"
        aria-label="System health"
        aria-expanded={open}
        onClick={() => setOpen((value) => !value)}
      >
        <span className={`ws-dot ${ready ? 'online' : error ? 'offline' : ''}`} />
        <span>
          {ready ? 'Systems online' : error ? 'API unavailable' : health ? 'System degraded' : 'Checking API'}
        </span>
      </button>
      {open && (
        <section className="ws-status-details" aria-label="System health">
          <strong>System health</strong>
          <dl>
            <dt>
              <Database size={14} /> Database
            </dt>
            <dd>{health ? (health.db_connected ? 'Connected' : 'Disconnected') : '—'}</dd>
            <dt>
              <Cpu size={14} /> Kernel
            </dt>
            <dd>{health ? (health.rust_pyo3_kernel ? 'Rust / PyO3' : 'Python') : '—'}</dd>
            <dt>
              <Workflow size={14} /> Model
            </dt>
            <dd>
              {health?.model_version || (health?.dataco_model_loaded ? 'Loaded' : health ? 'Fallback' : '—')}
            </dd>
            <dt>
              <ScanLine size={14} /> Schema
            </dt>
            <dd>{health?.feature_schema_version || '—'}</dd>
          </dl>
        </section>
      )}
    </div>
  )
}

function WorkspacePanel({ page, health, healthError }) {
  const preview = page === 'preview'
  const tour = useWalkthrough()
  const token = getToken()
  const { data: user, loading, error, reload } = useData(token && !preview ? '/v1/auth/me' : null)
  const [refresh, setRefresh] = useState(0)
  const [menu, setMenu] = useState(false)
  const [seeding, setSeeding] = useState(false)
  const [seedNotice, setSeedNotice] = useState(null)
  const [signingOut, setSigningOut] = useState(false)
  const role = preview ? 'owner' : user?.role
  const canSeed = !preview && (role === 'owner' || role === 'buyer')
  const activePage = preview ? location.pathname.split('/')[2] || 'dashboard' : page
  const dashboard = activePage === 'dashboard'
  const [generation, reset] = useState(0)
  const group = groups.find(([, pages]) => pages.some(([key]) => key === activePage))
  const section = group?.[0]
  const title = group?.[1].find(([key]) => key === activePage)?.[1] || 'Workspace'

  useEffect(() => {
    setMenu(false)
  }, [activePage])
  useEffect(() => {
    if (!menu) return
    function onKeyDown(event) {
      if (event.key === 'Escape') setMenu(false)
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [menu])
  useEffect(() => {
    if (!token && !preview) navigate('/login')
  }, [token, preview])

  async function signout() {
    if (signingOut) return
    setSigningOut(true)
    try {
      setToken('')
      if (user?.auth_method === 'dynamic_xyz' && dynamicEnvironment) {
        const sdk = await dynamicSdk()
        await sdk.logout()
      }
    } catch {
      // The Leadlock session has already ended.
    } finally {
      navigate('/login')
    }
  }

  async function seed() {
    if (seeding) return
    setSeeding(true)
    setSeedNotice(null)
    try {
      const result = await api('/v1/demo/seed', 'POST')
      setRefresh((value) => value + 1)
      setSeedNotice({
        text: `Demo records are ready. Sample purchase order ${result.sample_po}.`,
      })
    } catch (error) {
      setSeedNotice({ error: true, text: message(error) })
    } finally {
      setSeeding(false)
    }
  }

  if (!token && !preview) return null
  return (
    <div className="ws-shell" data-demo={preview} id="overview">
      {menu && <div className="ws-menu-scrim" onClick={() => setMenu(false)} aria-hidden="true" />}
      <aside id="workspace-sidebar" className={`ws-sidebar ${menu ? 'open' : ''}`}>
        <div className="ws-sidebar-brand">
          <Brand />
          <button className="ws-menu-toggle" onClick={() => setMenu(false)} aria-label="Close navigation">
            <X size={18} />
          </button>
        </div>
        <nav className="ws-navigation" aria-label="Workspace navigation">
          {groups.map(([label, pages]) => (
            <div className="ws-navigation-group" key={label}>
              <span>{label}</span>
              {pages
                .filter(([key]) => key !== 'team' || role === 'owner')
                .map(([key, label, Icon]) => (
                  <Link
                    key={key}
                    to={`/${key}`}
                    className={`ws-nav-link ${activePage === key ? 'active' : ''}`}
                    aria-current={activePage === key ? 'page' : undefined}
                    onClick={() => setMenu(false)}
                  >
                    <Icon size={17} />
                    {label}
                    {activePage === key && <ChevronRight className="ws-nav-arrow" size={14} />}
                  </Link>
                ))}
              {preview && dashboard && label === 'Overview' && <DemoOutline generation={generation} />}
            </div>
          ))}
        </nav>
        <div className="ws-sidebar-footer">
          {preview ? (
            <Link to={BASE ? '/login' : '/'} className="ws-nav-link">
              <LogOut size={16} />
              {BASE ? 'Sign in' : 'Back to website'}
            </Link>
          ) : (
            <button onClick={signout} disabled={signingOut} className="ws-signout">
              <LogOut size={16} />
              {signingOut ? 'Signing out…' : 'Sign out'}
            </button>
          )}
        </div>
      </aside>
      <div className="ws-body">
        <header className="ws-topbar">
          <button
            className="ws-menu-toggle"
            onClick={() => setMenu((value) => !value)}
            aria-label="Toggle navigation"
            aria-expanded={menu}
            aria-controls="workspace-sidebar"
          >
            <Menu size={20} />
          </button>
          <div className="ws-workspace-id">
            <div className="ws-workspace-icon">
              <Building2 size={17} />
            </div>
            <div className="ws-workspace-label">
              <strong>{preview ? 'Demo Workspace' : user?.workspace_name || 'Workspace'}</strong>
              {user && <small>{user.tenant_id}</small>}
            </div>
            {preview ? <Badge value="Sandbox" /> : role && <Badge value={role} />}
          </div>
          <div className="ws-topbar-actions">
            {!preview && <SystemStatus health={health} error={healthError} />}
            {preview && (
              <button
                className="demo-reset"
                onClick={() => {
                  if (!window.confirm('Reset this demo tab? All sample changes will be discarded.')) return
                  tour.stop()
                  resetDemo()
                  reset((n) => n + 1)
                  navigate('/preview')
                }}
              >
                Reset demo
              </button>
            )}
            {preview && BASE && (
              <Link to="/signup" className="ws-secondary-action ws-preview-cta">
                Create workspace <ArrowRight size={13} />
              </Link>
            )}
            {canSeed && (
              <button
                className="ws-quick-seed"
                onClick={seed}
                disabled={seeding}
                aria-label="Seed Demo Workspace"
              >
                <FlaskConical size={15} />
                <span>{seeding ? 'Seeding…' : 'Seed demo'}</span>
              </button>
            )}
            <ThemeButton storageKey={preview ? 'll-preview-theme' : 'll-theme'} />
          </div>
        </header>
        <main className="ws-content" key={generation + ':' + (tour?.run || 0)}>
          {preview && (
            <div className="demo-note">
              <FlaskConical size={15} />
              <span>Interactive demo · Simulated actions stay in this tab. Use sample data only.</span>
              {tour.step === 'idle' && <Walkthrough />}
              <Link to="/docs">
                Guide <ArrowRight size={13} />
              </Link>
            </div>
          )}
          {preview && tour.step !== 'idle' && <Walkthrough />}
          <div className="ws-location">
            <span>{section}</span>
            <ChevronRight size={14} />
            <strong>{title}</strong>
          </div>

          {seedNotice && (
            <div
              className={seedNotice.error ? 'error' : 'notice'}
              role={seedNotice.error ? 'alert' : 'status'}
            >
              {seedNotice.text}
            </div>
          )}
          {(preview || user) &&
            (dashboard ? (
              <Dashboard
                preview={preview}
                refresh={refresh}
                seed={seed}
                seeding={seeding}
                canSeed={canSeed}
              />
            ) : activePage === 'team' && role !== 'owner' ? (
              <div className="panel ws-page-state" role="alert">
                Only workspace owners can manage the team and API keys.
              </div>
            ) : activePage === 'signals' || activePage === 'proposals' ? (
              <Decisions key={activePage} page={activePage} role={role} refresh={refresh} />
            ) : (
              <Operations key={activePage} page={activePage} role={role} refresh={refresh} />
            ))}
          {loading && !user && (
            <div className="panel ws-page-state" role="status">
              Loading workspace…
            </div>
          )}
          {error && error.status !== 401 && (
            <div className="panel ws-page-state">
              <div className="error" role="alert">
                {message(error)}
              </div>
              <button onClick={reload}>Retry</button>
            </div>
          )}
        </main>
      </div>
    </div>
  )
}

const readable = (value) =>
  value
    ?.replaceAll('_', ' ')
    .toLowerCase()
    .replace(/^./, (c) => c.toUpperCase())

const outline = [
  ['shipment-status', 'Shipment'],
  ['proposals', 'Proposals & alerts'],
  ['receipts', 'Risk posture'],
]
function DemoOutline({ generation }) {
  const [current, highlight] = useState('')
  useEffect(() => {
    function read() {
      const visible = outline.filter(
        ([id]) => document.getElementById(id)?.getBoundingClientRect().top < innerHeight * 0.42,
      )
      const end = scrollY > 0 && scrollY + innerHeight >= document.documentElement.scrollHeight - 2
      highlight(end ? 'receipts' : scrollY < 10 ? '' : visible.at(-1)?.[0] || '')
    }
    const watcher = new ResizeObserver(read)
    watcher.observe(document.querySelector('.ws-content'))
    window.addEventListener('scroll', read, { passive: true })
    window.addEventListener('resize', read)
    return () => {
      watcher.disconnect()
      window.removeEventListener('scroll', read)
      window.removeEventListener('resize', read)
    }
  }, [generation])
  return (
    <div className="demo-outline">
      {outline.map(([id, label]) => (
        <a key={id} href={'#' + id} aria-current={current === id ? 'location' : undefined}>
          {label}
        </a>
      ))}
    </div>
  )
}

function ShipmentTracker({ data, embedded }) {
  const order = data.shipment
  if (!order) return null
  const arrived = order.received_quantity
  const transit = Math.max(0, Math.min(order.demoShipped ?? 40, order.quantity) - arrived)
  const delayed = order.remaining_quantity - transit
  const closed = ['delivered', 'cancelled'].includes(order.status)
  return (
    <section className="panel tracker" id="shipment-status">
      <div className="tracker-art">
        <Dispatch progress={0.53} />
      </div>
      <div className="tracker-order">
        <span>{closed || !transit ? readable(order.status) : 'Partial shipment'}</span>
        <h2>{order.po_number}</h2>
        <code>
          {order.sku} · {order.supplier_code}
        </code>
      </div>
      <div className="tracker-progress">
        <div>
          <strong>{closed ? arrived + ' received' : transit + ' in transit'}</strong>
          <b>{closed ? 'Closed' : delayed + (order.demoDelay === 0 ? ' remaining' : ' delayed')}</b>
        </div>
        <div className="shipment-line">
          <i style={{ width: (100 * (arrived + (closed ? 0 : transit))) / order.quantity + '%' }} />
        </div>
        <div>
          <span>{arrived} received</span>
          <span>
            {closed
              ? 'Order closed'
              : order.demoDelay === 0
                ? 'On schedule'
                : (order.demoDelay ?? 14) + ' days late'}
          </span>
        </div>
      </div>
      <Link
        className="primary btn"
        to={embedded ? '/preview/proposals?id=1' : '/proposals?id=' + data.shipmentProposal}
      >
        Review plan <ArrowRight size={15} />
      </Link>
    </section>
  )
}

export function HeroDashboard({ shipment }) {
  return (
    <div className="hero-dashboard">
      <nav className="tower-sidebar" aria-label="Open demo sections">
        {groups.map(([label, pages]) => (
          <div key={label}>
            <span>{label}</span>
            {pages.map(([key, title, Icon]) => (
              <Link key={key} to={key === 'dashboard' ? '/preview' : '/preview/' + key}>
                <Icon size={15} />
                {title}
              </Link>
            ))}
          </div>
        ))}
      </nav>
      <Dashboard shipment={shipment} preview />
    </div>
  )
}

export function Dashboard({ refresh, seed, seeding, canSeed, preview = false, shipment = null }) {
  const {
    data: summary,
    loading,
    error,
    reload,
  } = useData(shipment !== null ? null : '/v1/dashboard/summary', refresh)
  const embedded = preview && shipment !== null
  const data =
    embedded && shipment < 0.52
      ? {
          ...previewData,
          kpis: { ...previewData.kpis, pending_approvals: previewData.kpis.pending_approvals - 1 },
          recent_proposals: previewData.recent_proposals.slice(1),
        }
      : embedded
        ? previewData
        : summary
  const destination = (path) => (embedded ? '/preview' + path : path)
  const kpis = data?.kpis
  const empty = kpis && !kpis.total_skus && !kpis.open_pos && !data.recent_proposals?.length
  return (
    <div className="ws-dashboard">
      <div className="ws-dashboard-title">
        <div>
          {embedded ? <h2>Control Tower</h2> : <h1>Control Tower</h1>}
          <p>
            {preview
              ? 'Try a supplier update in Inbox Triage, review the plan, then record a delivery.'
              : 'Monitor purchase orders, inventory health, and procurement decisions.'}
          </p>
        </div>
        {preview && !embedded && (
          <Link className="btn primary" to="/signals">
            Try inbox triage <ArrowRight size={15} />
          </Link>
        )}
        {!preview && data && (
          <Link className="btn primary" to="/proposals">
            Decision Queue <ArrowRight size={16} />
          </Link>
        )}
      </div>
      {error && (
        <div className="panel ws-page-state">
          <div className="error" role="alert">
            {message(error)}
          </div>
          <button onClick={reload}>Retry</button>
        </div>
      )}
      {!error && loading && !data && (
        <div className="panel ws-page-state" role="status">
          Loading dashboard…
        </div>
      )}
      {data && (
        <>
          <div className="ws-kpis">
            {metrics.map(([label, key, Icon, description, href, tone]) => (
              <Link
                key={key}
                to={destination(`/${href}`)}
                className="ws-kpi panel"
                data-metric={key}
                title={description}
              >
                <div className="ws-kpi-head">
                  <span className={`ws-kpi-icon ${tone}`}>
                    <Icon size={17} />
                  </span>
                  <ArrowDownRight className="ws-kpi-arrow" size={15} />
                </div>
                <span className="ws-kpi-label">{label}</span>
                <strong>
                  {key === 'projected_savings_usd' ? (
                    <span className="ws-kpi-amount" title={exactSavings.format(kpis[key])}>
                      {kpiSavings.format(embedded ? Math.round(kpis[key] * shipment) : kpis[key])}
                    </span>
                  ) : key === 'master_data_health_score' ? (
                    <>
                      {decimal.format(embedded ? Math.round(kpis[key] * shipment) : kpis[key])}
                      <small> / 100</small>
                    </>
                  ) : (
                    integer.format(kpis[key])
                  )}
                </strong>
                <span className="ws-kpi-description">{description}</span>
              </Link>
            ))}
          </div>
          <div className="ws-kpi-secondary">
            <span>
              <Box size={14} /> <strong>{integer.format(kpis.total_skus)}</strong> active SKUs
            </span>
            <span>
              <Workflow size={14} /> <strong>{integer.format(kpis.auto_executed_actions)}</strong>{' '}
              auto-executed actions
            </span>
            <span>
              <ShieldCheck size={14} />{' '}
              {empty
                ? 'No inventory to audit'
                : kpis.safe_for_autonomy
                  ? 'Data audit passed'
                  : 'Data audit flagged autonomy risk'}
            </span>
          </div>
          {empty && (
            <section className="panel ws-onboarding">
              <div className="ws-panel-icon">
                <Database size={23} />
              </div>
              <div>
                <h2>Bring your operations into view</h2>
                <p>
                  {canSeed
                    ? 'Load a sample purchase order and inventory, or upload your own data through ERP Connectors.'
                    : 'A buyer or owner can add inventory and purchase orders to get this workspace started.'}
                </p>
              </div>
              {canSeed && (
                <div className="ws-onboarding-actions">
                  <button className="primary" onClick={seed} disabled={seeding}>
                    <FlaskConical size={16} />
                    {seeding ? 'Seeding…' : 'Seed Demo Workspace'}
                  </button>
                  <Link to="/connectors" className="ws-secondary-action">
                    <Upload size={16} />
                    Upload CSV
                  </Link>
                </div>
              )}
            </section>
          )}
          {preview && <ShipmentTracker data={data} embedded={embedded} />}
          <div className="ws-dashboard-middle">
            <RecentProposals
              proposals={data.recent_proposals || []}
              destination={destination}

              embedded={embedded}
            />
            <DriftAlerts alerts={data.drift_alerts || []} destination={destination} />
          </div>
          <BanditChart bandit={data.bandit_rl} destination={destination} />
        </>
      )}
    </div>
  )
}

function RecentProposals({ proposals, destination, embedded }) {
  const [status, filter] = useState('all')
  useEffect(() => {
    if (status !== 'all' && !proposals.some((row) => row.status === status)) filter('all')
  }, [proposals, status])
  const shown = proposals.filter((row) => status === 'all' || row.status === status)
  const max = Math.max(1, ...proposals.map((row) => row.expected_savings_usd || 0))
  return (
    <section className="panel ws-dashboard-panel" id={embedded ? undefined : 'proposals'}>
      <header>
        <div className="ws-panel-heading">
          <ClipboardCheck size={19} />
          <h2>Recent proposals</h2>
        </div>
        {embedded ? (
          <Link to={destination('/proposals')} className="ws-panel-link">
            Decision Queue <ArrowRight size={14} />
          </Link>
        ) : (
          <StatusFilter
            label="Filter recent proposals"
            rows={proposals}
            value={status === 'all' ? '' : status}
            onChange={(value) => filter(value || 'all')}
          />
        )}
      </header>
      {proposals.length ? (
        <div className="table-wrap">
          <table className="ws-recent-table">
            <thead>
              <tr>
                <th>Purchase order</th>
                <th>Status</th>
                <th>Tier / Critic</th>
                <th>Expected savings</th>
              </tr>
            </thead>
            <tbody>
              {shown.map((row) => (
                <tr
                  key={row.id}
                  onClick={(event) => {
                    if (!event.target.closest('a') && !window.getSelection()?.toString())
                      event.currentTarget.querySelector('a')?.click()
                  }}
                >
                  <td>
                    <Link to={destination(`/proposals?id=${encodeURIComponent(row.id)}`)}>
                      <strong>{row.po_number || `Proposal #${row.id}`}</strong>
                      <small>{row.sku}</small>
                    </Link>
                  </td>
                  <td>
                    <Badge value={row.status}>{readable(row.status)}</Badge>
                  </td>
                  <td>
                    <span className="ws-tier">{readable(row.policy_tier) || '—'}</span>
                    <small>{row.critic_verdict || '—'}</small>
                  </td>
                  <td>
                    <Money value={row.expected_savings_usd} />
                    {
                      <div className="saving-meter">
                        <i
                          style={{ width: Math.max(0, ((row.expected_savings_usd || 0) * 100) / max) + '%' }}
                        />
                      </div>
                    }
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <div className="ws-panel-empty">
          <Inbox size={20} />
          <span>No proposals yet</span>
          <small>Proposals generated from inbox signals will appear here.</small>
        </div>
      )}
    </section>
  )
}

function DriftAlerts({ alerts, destination }) {
  return (
    <section className="panel ws-dashboard-panel" id="risk">
      <header>
        <div className="ws-panel-heading">
          <Activity size={19} />
          <h2>CUSUM drift alerts</h2>
        </div>
        <Link to={destination('/risk')} className="ws-panel-link">
          View risk <ArrowRight size={14} />
        </Link>
      </header>
      {alerts.length ? (
        <ul className="ws-alert-list">
          {alerts.map((alert) => (
            <li key={`${alert.entity_id}-${alert.code}`}>
              <TriangleAlert size={16} />
              <div>
                <div>
                  <strong>{alert.entity_id}</strong> <Badge value={alert.severity} />
                </div>
                <span>{alert.message}</span>
              </div>
            </li>
          ))}
        </ul>
      ) : (
        <div className="ws-panel-empty">
          <CircleCheck size={20} />
          <span>No active drift alerts</span>
          <small>Supplier drift and stale lead times surface here.</small>
        </div>
      )}
    </section>
  )
}

function BanditChart({ bandit, destination }) {
  const pulls = bandit?.pulls || []
  const max = Math.max(1, ...pulls)
  return (
    <section className="panel ws-dashboard-panel ws-bandit" id="receipts">
      <header>
        <div className="ws-panel-heading">
          <ChartNoAxesCombined size={19} />
          <h2>LinUCB learning</h2>
        </div>
        <Link to={destination('/receipts')} className="ws-panel-link">
          Receipts & learning <ArrowRight size={14} />
        </Link>
      </header>
      <div className="ws-bandit-content">
        <div className="ws-bandit-chart" aria-label="LinUCB pulls by risk posture">
          <span className="ws-bandit-axis">Risk posture · pulls</span>
          {arms.map(([label, multiplier], index) => (
            <div className="ws-bandit-row" key={label}>
              <span>{label}</span>
              <small>{multiplier.toFixed(2)}×</small>
              <div className="ws-bandit-track">
                <span style={{ width: `${((pulls[index] || 0) / max) * 100}%` }} />
              </div>
              <strong>{integer.format(pulls[index] || 0)}</strong>
            </div>
          ))}
        </div>
        <div className="ws-bandit-summary">
          <div>
            <small>Total updates</small>
            <strong>{integer.format(bandit?.total_updates || 0)}</strong>
          </div>
          <div>
            <small>Recent mean reward</small>
            <strong>{decimal.format(bandit?.recent_mean_reward || 0)}</strong>
          </div>
        </div>
      </div>
    </section>
  )
}

export default function Workspace({ page }) {
  const [healthTick, setHealthTick] = useState(0)
  const preview = page === 'preview'
  const { data: health, error } = useData(preview || !BASE ? null : '/health', healthTick)
  useEffect(() => {
    if (preview || !BASE) return
    const timer = window.setInterval(() => setHealthTick((tick) => tick + 1), 15000)
    return () => window.clearInterval(timer)
  }, [preview])
  if (!BASE && !preview)
    return (
      <div className="ws-auth">
        <header className="ws-auth-header">
          <Brand />
        </header>
        <main className="ws-auth-side">
          <section className="ws-auth-card stack">
            <h1>Explore Leadlock</h1>
            <p>
              This public demo uses sample data. Sign-in and live workspaces require a connected Leadlock API.
            </p>
            <Link className="btn primary" to="/preview">
              Try the demo <ArrowRight />
            </Link>
            <Link to="/docs">Read the setup guide</Link>
          </section>
        </main>
      </div>
    )
  return page === 'login' || page === 'signup' ? (
    <Auth key={page} page={page} health={health} />
  ) : (
    <WorkspaceClient.Provider value={preview ? demoApi : api}>
      {preview ? (
        <WalkthroughProvider>
          <WorkspacePanel page={page} health={health} healthError={error} />
        </WalkthroughProvider>
      ) : (
        <WorkspacePanel page={page} health={health} healthError={error} />
      )}
    </WorkspaceClient.Provider>
  )
}
