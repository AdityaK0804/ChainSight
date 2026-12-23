import React, { lazy, Suspense, useEffect, useState } from 'react'
import { createRoot } from 'react-dom/client'
import '@fontsource-variable/inter/index.css'
import '@fontsource/ibm-plex-mono/latin-400.css'
import '@fontsource/ibm-plex-mono/latin-500.css'
import '@fontsource-variable/newsreader'
import '@fontsource-variable/newsreader/wght-italic.css'
import './base.css'
import './interactions.css'
document.addEventListener('click', (event) => {
  if (
    !event.isTrusted ||
    !event.target.closest('.primary:not(:disabled)') ||
    !matchMedia('(pointer: coarse)').matches ||
    matchMedia('(prefers-reduced-motion: reduce)').matches
  )
    return
  navigator.vibrate?.(8)
})
import Landing from './Landing'
import { Concepts } from './Concepts'
const Docs = lazy(() => import('./Docs'))
const Workspace = lazy(() => import('./Workspace'))

function App() {
  const [url, set] = useState(location.href)
  useEffect(() => {
    const update = () => set(location.href)
    window.addEventListener('popstate', update)
    return () => window.removeEventListener('popstate', update)
  }, [])
  const page = new URL(url).pathname.split('/')[1]
  React.useLayoutEffect(() => {
    document.documentElement.dataset.theme =
      localStorage.getItem(page === 'preview' ? 'll-preview-theme' : 'll-theme') || 'light'
  }, [page])
  useEffect(() => {
    document.title =
      page === 'docs'
        ? 'Customer documentation · Leadlock'
        : page === 'concepts'
          ? 'Compare shipment views · Leadlock'
          : page
            ? 'Leadlock · Operations Control Plane'
            : 'Leadlock — Promise-to-Receipt Decision Engine'
  }, [page])
  return page ? (
    <Suspense fallback={<p role="status">Opening workspace…</p>}>
      {page === 'docs' ? (
        <Docs />
      ) : page === 'concepts' ? (
        <Concepts />
      ) : (
        <Workspace key={page === 'preview' ? 'preview' : 'workspace'} page={page} />
      )}
    </Suspense>
  ) : (
    <Landing />
  )
}
createRoot(document.getElementById('root')).render(<App />)
