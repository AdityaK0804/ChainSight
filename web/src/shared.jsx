import React, { useState, useEffect, useRef, useCallback } from 'react'
import { Sun, Moon, X } from 'lucide-react'
export const BASE = (
  import.meta.env.VITE_API_URL || (import.meta.env.DEV ? 'http://localhost:8001' : '')
).replace(/\/+$/, '')
export const localActionsOnly = import.meta.env.VITE_LOCAL_ACTIONS_ONLY === 'true'
export const apiReference = BASE
  ? BASE + '/docs'
  : 'https://github.com/AdityaK0804/LeadLock/blob/main/docs/api.md'
export const getToken = () => sessionStorage.getItem('ll-token') || ''
export function setToken(value) {
  if (value) sessionStorage.setItem('ll-token', value)
  else sessionStorage.removeItem('ll-token')
}
export async function api(path, method = 'GET', body) {
  if (!BASE) throw new Error('Live workspaces are unavailable on this demo site.')
  const token = getToken()
  const res = await fetch(BASE + path, {
    method,
    headers: {
      ...(token ? { Authorization: 'Bearer ' + token } : {}),
      ...(body != null ? { 'Content-Type': 'application/json' } : {}),
    },
    body: body != null ? JSON.stringify(body) : undefined,
  }).catch(() => {
    throw new Error('Unable to reach Leadlock at ' + BASE + '. Check the API connection.')
  })
  const value = await res.text()
  let data
  try {
    data = JSON.parse(value)
  } catch {
    data = value
  }
  if (!res.ok) {
    const detail = data?.detail ?? data
    const message = Array.isArray(detail)
      ? detail.map((v) => v.loc?.slice(1).join(' ') + ' ' + v.msg).join(' · ')
      : typeof detail === 'string'
        ? detail
        : detail?.message || detail?.error || res.statusText
    if (res.status === 401 && token && getToken() === token && !path.startsWith('/v1/auth/login')) {
      setToken('')
      navigate('/login')
    }
    throw Object.assign(new Error(message || 'Request failed'), { status: res.status, detail })
  }
  return data
}
export const WorkspaceClient = React.createContext(api)
export const useApi = () => React.useContext(WorkspaceClient)
export function useData(path, refresh) {
  const request = useApi()
  const [state, set] = useState({}),
    [rev, bump] = useState(0)
  const reload = useCallback(() => bump((i) => i + 1), [])
  useEffect(() => {
    let current = true
    if (!path) return
    set((s) => ({ path, data: s.path === path ? s.data : null, loading: true }))
    request(path)
      .then((data) => {
        if (current) set({ data, path, loading: false })
      })
      .catch((e) => {
        if (current) set({ error: e.message, path, loading: false })
      })
    return () => {
      current = false
    }
  }, [path, refresh, rev, request])
  return { ...(path && state.path === path ? state : { data: null, loading: !!path }), reload }
}
export function navigate(to) {
  history.pushState({}, '', to)
  window.dispatchEvent(new PopStateEvent('popstate'))
  window.scrollTo({ top: 0, behavior: 'instant' })
}
export function Link({ to, onClick, ...props }) {
  if (
    useApi() !== api &&
    /^\/(dashboard|signals|proposals|orders|skus|suppliers|risk|receipts|policy|connectors|team)(?:[?#]|$)/.test(
      to,
    )
  )
    to = to === '/dashboard' ? '/preview' : '/preview' + to
  return (
    <a
      href={to}
      {...props}
      onClick={(e) => {
        onClick?.(e)
        if (!e.defaultPrevented && !e.metaKey && !e.ctrlKey && !e.shiftKey && e.button === 0) {
          e.preventDefault()
          navigate(to)
        }
      }}
    />
  )
}
export function Brand() {
  return (
    <Link to="/" className="brand">
      <svg width="33" height="34" viewBox="0 0 36 36" fill="currentColor" aria-hidden="true">
        <path d="M2 7 10 2.5V21l16 9-8 4.5L2 25.3z" />
        <path d="m14 5 8 4.5v5L34 21v6L14 16z" />
        <path d="m18 1 16 9v7L18 8z" />
      </svg>
      Leadlock
    </Link>
  )
}
export function ThemeButton({ storageKey = 'll-theme' }) {
  const [light, toggle] = useState(localStorage.getItem(storageKey) !== 'dark')
  return (
    <button
      aria-label="Toggle color theme"
      className="theme"
      onClick={() => {
        const theme = light ? 'dark' : 'light'
        document.documentElement.dataset.theme = theme
        localStorage.setItem(storageKey, theme)
        toggle(!light)
      }}
    >
      {light ? <Moon /> : <Sun />}
    </button>
  )
}
export function Badge({ value, children }) {
  const v = String(value ?? children ?? '').toLowerCase()
  const tone = /block|reject|unsafe/.test(v)
    ? 'red'
    : /zoho_sandbox/.test(v)
      ? 'violet'
      : /failed|review|drift/.test(v)
        ? 'orange'
        : /pending|fallback|tier_1|paused/.test(v)
          ? 'amber'
          : /verified|approved|auto|succeeded|zoho_live|safe|ready/.test(v)
            ? 'green'
            : 'cyan'
  return <span className={'badge ' + tone}>{children ?? value}</span>
}
const dollars = new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD' })
export function Money({ value }) {
  return <span className="mono">{value == null ? '—' : dollars.format(value)}</span>
}
export function Modal({ title, onClose, children }) {
  const ref = useRef(null)
  useEffect(() => {
    const d = ref.current
    d.showModal()
    return () => d.close()
  }, [])
  return (
    <dialog
      ref={ref}
      aria-label={typeof title === 'string' ? title : 'Dialog'}
      onCancel={(e) => {
        e.preventDefault()
        onClose()
      }}
    >
      <div className="row modal-head">
        <h2>{title}</h2>
        <button type="button" aria-label="Close" onClick={onClose}>
          <X />
        </button>
      </div>
      {children}
    </dialog>
  )
}
