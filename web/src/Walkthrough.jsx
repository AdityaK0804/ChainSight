import { createContext, useContext, useEffect, useState } from 'react'
import {
  ArrowRight,
  CheckCircle2,
  ClipboardCheck,
  Mail,
  PackageCheck,
  Route,
  ScanLine,
  X,
} from 'lucide-react'
import { navigate, Link } from './shared'
import { demoNeedsReset, resetDemo } from './demoApi'
import './walkthrough.css'

const seen = 'll-walkthrough-seen-v1'
const saved = 'll-walkthrough-progress-v1'
const order = 'PO-2026-0891'
const Tour = createContext(null)
export const useWalkthrough = () => useContext(Tour)

export function WalkthroughProvider({ children }) {
  const [run, setRun] = useState(0)
  const [state, setState] = useState(
    () =>
      JSON.parse(sessionStorage.getItem(saved)) || { step: localStorage.getItem(seen) ? 'idle' : 'welcome' },
  )
  function update(next) {
    if (next.step === 'idle') sessionStorage.removeItem(saved)
    else sessionStorage.setItem(saved, JSON.stringify(next))
    setState(next)
  }
  useEffect(() => {
    localStorage.setItem(seen, '1')
  }, [])
  function stop() {
    update({ step: 'idle' })
  }
  function start() {
    if (demoNeedsReset()) {
      if (
        !window.confirm(
          'This walkthrough starts with the original sample records. Reset this tab’s demo changes and begin?',
        )
      )
        return
      resetDemo()
    }
    setRun((previous) => previous + 1)
    update({ step: 'sample' })
    navigate('/preview/signals')
  }
  function preset(selected) {
    if (['sample', 'process'].includes(state.step)) update({ step: selected ? 'process' : 'sample' })
  }
  function processed(result) {
    if (!['sample', 'process', 'plan'].includes(state.step)) return
    if (result.parsed?.po_number === order && result.status === 'pending_approval' && result.proposal_id) {
      update({ step: 'plan', id: result.proposal_id })
    } else
      update({ step: 'sample', hint: 'Choose Partial shipment to generate a plan for this walkthrough.' })
  }
  function decided(id, status) {
    if (id !== state.id || state.step !== 'plan') return
    if (status === 'approved') update({ ...state, step: 'receipt', received: 0 })
    else if (status === 'rejected')
      update({ step: 'sample', hint: 'Plan rejected. Load Partial shipment again to try a new plan.' })
  }
  function recorded(result) {
    if (state.step !== 'receipt' || result.po_number !== order || result.idempotent_replay) return
    update({
      ...state,
      step: result.feedback_closed ? 'done' : 'receipt',
      received: result.received_quantity,
    })
  }
  return (
    <Tour.Provider value={{ ...state, run, start, stop, preset, processed, decided, recorded }}>
      {children}
    </Tour.Provider>
  )
}

function reveal(target) {
  const el = document.querySelector('[data-walk="' + target + '"]')
  if (!el) return
  el.focus({ preventScroll: true })
  el.scrollIntoView({
    block: 'center',
    behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth',
  })
}

export function Walkthrough() {
  const tour = useWalkthrough()
  const { step, id, received } = tour
  const plan = '/preview/proposals?id=' + id
  const onPlan =
    location.pathname === '/preview/proposals' &&
    new URLSearchParams(location.search).get('id') === String(id)
  const onReceipt = location.pathname === '/preview/receipts'
  const guides = {
    sample: [
      1,
      Mail,
      'Load a supplier email',
      tour.hint ||
        'Choose Partial shipment. The supplier can ship 40 units now and the other 60 are 14 days late.',
      '/preview/signals',
      'sample',
    ],
    process: [
      2,
      ScanLine,
      'Extract the delay',
      'Read the sample email, then choose Process signal to match it to PO-2026-0891.',
      '/preview/signals',
      'process',
    ],
    plan: onPlan
      ? [
          4,
          ClipboardCheck,
          'Approve the recovery plan',
          'Review the transfer, split order and costs. Keep the suggested quantities and choose Approve proposal.',
          plan,
          'approve',
        ]
      : [
          3,
          ClipboardCheck,
          'Review the extracted signal',
          'Check the shipment quantities and price in Extracted signal, then open the plan for PO-2026-0891.',
          plan,
        ],
    receipt: onReceipt
      ? [
          received ? 6 : 5,
          PackageCheck,
          received ? 'Record the remaining delivery' : 'Record the first delivery',
          received
            ? received +
              ' units received. Record the remaining ' +
              (100 - received) +
              ' to close the order and update learning.'
            : 'Check PO-2026-0891 and the quantity of 40. Leave Final receipt unchecked, then choose Record receipt.',
          '/preview/receipts',
          'receipt',
        ]
      : [
          received ? 6 : 5,
          PackageCheck,
          received ? 'Return to the remaining delivery' : 'Plan approved',
          received
            ? 'Return to Receipts & Learning to close the order.'
            : 'Leadlock logged your simulated actions. Go to Receipts & Learning to record the delivery.',
          '/preview/receipts',
        ],
    done: [
      6,
      CheckCircle2,
      'Receipt recorded',
      received +
        ' units received. The order is closed. Check the learning feedback below or return to Control Tower.',
    ],
  }
  const [n, Icon, title, body, path, target] = guides[step] || []
  const here = path && (path === location.pathname || (onPlan && path === plan))
  const highlight = here ? target : null
  useEffect(() => {
    if (!highlight) return
    const main = document.querySelector('.ws-content')
    main.dataset.walkStep = highlight
    return () => delete main.dataset.walkStep
  }, [highlight])
  if (step === 'idle')
    return (
      <button className="tour-launch" onClick={tour.start}>
        <Route />
        Walkthrough
      </button>
    )
  if (step === 'welcome')
    return (
      <section className="tour-banner welcome" aria-label="Demo walkthrough">
        <div className="tour-symbol">
          <Route />
        </div>
        <div className="tour-copy">
          <strong>From supplier email to receipt</strong>
          <p>Try six steps with a sample order. Review a delay, approve a plan and record two deliveries.</p>
        </div>
        <div className="tour-actions">
          <button onClick={tour.stop}>Skip tour</button>
          <button className="primary" onClick={tour.start}>
            Start walkthrough <ArrowRight />
          </button>
        </div>
      </section>
    )
  const done = step === 'done'
  return (
    <section className="tour-banner guiding" aria-label="Demo walkthrough">
      <div className="tour-symbol">
        <Icon />
      </div>
      <div className="tour-copy" aria-live="polite">
        <span>{done ? 'Complete' : 'Step ' + n + ' of 6'}</span>
        <strong>{title}</strong>
        <p>{body}</p>
      </div>
      <div className="tour-actions">
        {done ? (
          <button
            className="primary"
            onClick={() => {
              tour.stop()
              navigate('/preview')
            }}
          >
            Finish walkthrough <CheckCircle2 />
          </button>
        ) : here && target ? (
          <button onClick={() => reveal(target)}>
            Show me <ArrowRight />
          </button>
        ) : (
          <Link className="btn primary" to={path}>
            {step === 'plan' ? 'Review plan' : step === 'receipt' ? 'Open receipts' : 'Return to inbox'}{' '}
            <ArrowRight />
          </Link>
        )}
        <button aria-label="Exit walkthrough" title="Exit walkthrough" onClick={tour.stop}>
          <X />
        </button>
      </div>
      <div className="tour-track">
        <i style={{ width: (done ? 100 : ((n - 1) / 6) * 100) + '%' }} />
      </div>
    </section>
  )
}
