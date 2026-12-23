import React, { useEffect, useState, useRef } from 'react'
import { ArrowRight, ArrowUpRight, Check, ArrowDown } from 'lucide-react'
import { Link } from './shared'
import { options, Illustration, smooth } from './Concepts'
import Dispatch from './Dispatch'
import './story.css'
import './journey.css'
const PreviewDashboard = React.lazy(() =>
  import('./Workspace').then((module) => ({ default: module.HeroDashboard })),
)
const driveEnd = 0.845
// Reserve the last fifth of the sticky section for reading the dashboard.
const journeyFraction = 0.8
const counterDuration = 1350

const full = {
  id: 'journey',
  label: 'Full journey',
  steps: ['Delay reported', 'Loading', 'Sealed', 'On trailer', 'In transit'],
}
const milestones = [
  [
    'Supplier update',
    '40 units are ready to ship.',
    'The supplier can send 40 of 100 units today. Leadlock flags the remaining 60 as 14 days late.',
  ],
  [
    'Loading',
    'The first 40 units go in.',
    'The shipment is packed against PO-2026-0891. The other 60 units still need a recovery plan.',
  ],
  [
    'Recovery options',
    'Doors sealed. A backup plan is ready.',
    'Leadlock checks donor inventory and backup supplier limits before sending the proposed split order for review.',
  ],
  [
    'Transfer to trailer',
    'From the yard to the truck.',
    'The crane sets the container on the trailer. The buyer can review the recovery plan while the first batch waits for dispatch.',
  ],
  [
    'Dispatch',
    '40 in transit. 60 still delayed.',
    'An ERP dispatch update marks the order in transit. Leadlock keeps it open until the warehouse records the receipt.',
  ],
]

function ShipmentUpdate({ p, active, timeline }) {
  const final = smooth(0.785, 0.91, timeline)
  const started = final >= 0.99
  const [metrics, setMetrics] = useState(0)
  useEffect(() => {
    if (!started) {
      setMetrics(0)
      return
    }
    let frame
    const start = performance.now()
    function tick(now) {
      const elapsed = now - start
      setMetrics(smooth(0, counterDuration, elapsed))
      if (elapsed < counterDuration) frame = requestAnimationFrame(tick)
    }
    frame = requestAnimationFrame(tick)
    return () => cancelAnimationFrame(frame)
  }, [started])
  return (
    <div
      className="shipment-update"
      data-final={final > 0.01}
      style={{
        '--finish': final,
        '--pass': smooth(0.79, 0.89, p),
        '--reveal': smooth(0.16, 0.76, final),
        opacity: smooth(0.155, 0.235, p),
        visibility: p < 0.155 ? 'hidden' : undefined,
      }}
      aria-label="Example dashboard update"
    >
      <div
        className="shipment-summary"
        style={{ opacity: 1 - smooth(0.16, 0.49, final), visibility: final > 0.49 ? 'hidden' : undefined }}
      >
        <div className="summary-heading">
          <span className="record-dot" /> Control Tower <small>Demo</small>
        </div>
        <div className="order-state">
          <code>PO-2026-0891</code>
          <strong key={active}>{active === 3 && p < 0.815 ? 'On crane' : full.steps[active]}</strong>
        </div>
        <div className="consignment-bar">
          <i
            style={{
              width: active >= 2 ? '40%' : '0%',
              background: active === 4 ? 'var(--green)' : '#44474b',
            }}
          />
          <i />
        </div>
        <div className="shipment-counts">
          <div>
            <b>{active === 4 ? 40 : 0}</b>In transit
          </div>
          <div>
            <b>60</b>Delayed
          </div>
          <div>
            <b>0</b>Received
          </div>
        </div>
      </div>
      {timeline > 0.55 && (
        <div
          className="expanded-tower ws-shell"
          inert={final < 0.98 ? '' : undefined}
          aria-hidden={final < 0.98}
          style={{ visibility: final > 0.16 ? 'visible' : 'hidden' }}
          data-updated={metrics >= 0.52}
        >
          <div className="tower-chrome">
            <span>
              <span className="record-dot" /> Leadlock / Demo workspace
            </span>
            <Link to="/preview" className="tower-open">
              Open dashboard <ArrowUpRight size={14} />
            </Link>
          </div>
          <React.Suspense fallback={<p role="status">Loading dashboard…</p>}>
            <PreviewDashboard preview shipment={metrics} />
          </React.Suspense>
        </div>
      )}
    </div>
  )
}

const angle = [
  [
    'Supplier update',
    'Only 40 units shipped.',
    'Leadlock matches the email to PO-2026-0891 and flags the remaining 60 units as 14 days late.',
  ],
  [
    'Recovery options',
    'Find stock without draining another warehouse.',
    'The optimizer compares transfers, split orders and expedites. The Rust critic tests demand surges and longer delays.',
  ],
  [
    'Buyer review',
    'A verified plan, ready for approval.',
    'Transfer 35 units from WH-B and order 60 from SUP-IN. The buyer reviews the cost before anything reaches the ERP.',
  ],
]
const journeys = {
  journey: milestones,
  angle,
  dock: [
    [
      'Incoming order',
      'Only 40 units shipped.',
      'The supplier confirms that 60 units will arrive two weeks late. The warehouse expects a partial delivery.',
    ],
    [
      'At the dock',
      'Count what arrived.',
      'The receiving team checks the pallet against PO-2026-0891 and records 40 units in Leadlock.',
    ],
    [
      'Partial receipt',
      'Keep the other 60 units open.',
      'The order shows a partial receipt. Forecast feedback waits until the final delivery is recorded.',
    ],
  ],
  truck: [
    [
      'Shipment notice',
      'Only 40 units shipped.',
      'The supplier reports a partial shipment. Leadlock separates the 40 available units from the 60 still delayed.',
    ],
    [
      'Loading',
      'The first batch is ready to move.',
      'The container goes onto the trailer. Buyers can review backup supply for the remaining units in the Decision Queue.',
    ],
    [
      'Dispatch',
      'The truck leaves. The order stays open.',
      'A dispatch update from the ERP marks the order in transit. Received units stay at zero until the warehouse records a receipt.',
    ],
  ],
}
export default function ShipmentStory({ focusStage }) {
  const wrap = useRef(null)
  const [variant, select] = useState(
    () => options.find((item) => item.id === new URLSearchParams(location.search).get('hero')) ?? full,
  )
  const combined = variant.id === full.id
  const scenes = journeys[variant.id]
  function changeView(next) {
    const url = new URL(location.href)
    url.searchParams.set('hero', next.id)
    history.replaceState(history.state, '', url)
    select(next)
  }
  const [position, set] = useState({ p: 0, x: 0, y: 0 })
  useEffect(() => {
    const node = wrap.current,
      hero = node.querySelector('.hero'),
      art = node.querySelector('.graphic')
    const reduced = matchMedia('(prefers-reduced-motion: reduce)')
    let frame,
      last = 0,
      current = null
    function render(now = performance.now()) {
      frame = 0
      const bounds = node.getBoundingClientRect()
      const distance = node.offsetHeight - hero.offsetHeight
      // Let tall mobile layouts scroll normally until the bottom controls are in view.
      const overflow = distance ? Math.max(0, hero.offsetHeight - window.innerHeight) : 0
      hero.style.top = -overflow + 'px'
      hero.style.setProperty('--overflow', overflow + 'px')
      hero.style.setProperty('--tower-width', hero.offsetWidth - 2 + 'px')
      const released = -bounds.top - overflow - distance
      const exit = distance && !reduced.matches ? smooth(0, innerHeight * 0.9, released) : 0
      hero.style.setProperty('--tower-exit', exit)
      const target =
        distance > 0 && !reduced.matches ? Math.min(1, Math.max(0, (-bounds.top - overflow) / distance)) : 0
      // Smooth discrete wheel ticks without taking control of page scrolling.
      const elapsed = last ? Math.min(48, now - last) : 16
      last = now
      if (current === null || reduced.matches || bounds.bottom < 0 || bounds.top > innerHeight)
        current = target
      const delta = target - current
      if (Math.abs(delta) < 0.00025) current = target
      else {
        const gain = 1 - Math.exp(-elapsed / 96)
        current += Math.sign(delta) * Math.min(Math.abs(delta) * gain, elapsed * 0.00165)
        frame = requestAnimationFrame(render)
      }
      const p = current
      const x = hero.offsetWidth / 2 - art.offsetLeft - art.offsetWidth / 2
      const y = overflow + (hero.offsetHeight - overflow) * 0.36 - art.offsetTop - art.offsetHeight / 2
      set((prev) => (prev.p === p && prev.x === x && prev.y === y ? prev : { p, x, y }))
    }
    function update() {
      if (!frame) frame = requestAnimationFrame(render)
    }
    const observer = new ResizeObserver(update)
    observer.observe(hero)
    observer.observe(node)
    window.addEventListener('scroll', update, { passive: true })
    window.addEventListener('resize', update)
    reduced.addEventListener('change', update)
    render()
    return () => {
      observer.disconnect()
      window.removeEventListener('scroll', update)
      window.removeEventListener('resize', update)
      reduced.removeEventListener('change', update)
      cancelAnimationFrame(frame)
    }
  }, [])
  const { p: progress, x, y } = position
  const timeline = combined ? Math.min(1, progress / journeyFraction) : progress
  const p = combined ? Math.min(1, timeline / driveEnd) : timeline
  const reveal = combined ? smooth(0.785, 0.91, timeline) : 0
  const move = smooth(0, combined ? 0.22 : 0.31, p)

  const active = combined
    ? [0.315, 0.594, 0.725, 0.866].filter((limit) => p >= limit).length
    : p < 0.49
      ? 0
      : p < 0.76
        ? 1
        : 2
  const copy = 1 - smooth(0, combined ? 0.125 : 0.18, p)
  return (
    <div className="shipment" data-progress={progress.toFixed(3)} data-variant={variant.id} ref={wrap}>
      <section className="hero">
        <div
          className="intro"
          style={{
            opacity: copy,
            transform: 'translateY(' + (copy - 1) * 38 + 'px)',
            visibility: copy === 0 ? 'hidden' : 'visible',
          }}
        >
          <h1>
            Stop managing
            <br />
            supplier delays
            <br />
            <em>in spreadsheets.</em>
          </h1>
          <p>
            Turn supplier emails and packing slips into verified warehouse transfers, split orders and freight
            expedites. Use the Leadlock dashboard or plug the API into your existing system.
          </p>
          <div className="row">
            <Link to="/preview" className="btn primary">
              View dashboard <ArrowRight />
            </Link>
            <a className="btn" href="#api">
              Explore API <ArrowUpRight />
            </a>
          </div>
        </div>
        <div
          className="graphic"
          style={{
            transform: 'translate(' + x * move + 'px,' + y * move + 'px)',
            '--move': move,
          }}
        >
          {combined ? <Dispatch journey progress={p} /> : <Illustration variant={variant.id} p={p} />}
          <div className="callouts" style={{ opacity: copy, visibility: copy === 0 ? 'hidden' : 'visible' }}>
            <a className="pin pin-in" href="#pipeline" onClick={() => focusStage({ index: 0, manual: true })}>
              PO-2026-0891 <b>+14 days</b>
            </a>
            <a
              className="pin pin-out"
              href="#pipeline"
              onClick={() => focusStage({ index: 4, manual: true })}
            >
              <Check />
              {combined
                ? '40 / 100 units'
                : variant.id === 'angle'
                  ? 'Plan verified'
                  : variant.id === 'truck'
                    ? 'Dispatch update'
                    : 'Partial receipt'}
            </a>
          </div>
        </div>
        {combined ? (
          <ShipmentUpdate p={p} active={active} timeline={timeline} />
        ) : (
          <div className="shipment-record" aria-hidden="true" style={{ opacity: smooth(0.27, 0.36, p) }}>
            <div>
              <span className="record-dot" />
              Leadlock <span>Example</span>
            </div>
            <code>PO-2026-0891</code>
            <strong key={variant.id + active}>{variant.steps[active]}</strong>
            <div className="record-progress">
              {variant.steps.map((step, i) => (
                <i className={i <= active ? 'done' : ''} key={step} />
              ))}
            </div>
          </div>
        )}
        <div
          className="story-frame"
          style={{
            opacity: combined ? smooth(0.13, 0.2, p) * (1 - smooth(0, 0.42, reveal)) : smooth(0.2, 0.32, p),
          }}
          aria-hidden="true"
        >
          <div key={active} className="story-step">
            <small>
              <span className="step-number">
                0{active + 1} / 0{scenes.length} &nbsp; {scenes[active][0]}
              </span>
              <span className="step-status">
                PO-2026-0891 · {combined && active === 3 && p < 0.815 ? 'On crane' : variant.steps[active]}
              </span>
            </small>
            <h2>{scenes[active][1]}</h2>
            <p>{scenes[active][2]}</p>
          </div>
          <div className="story-track">
            <span style={{ transform: 'scaleX(' + p + ')' }} />
          </div>
        </div>
        {!combined && (
          <div className="view-controls" role="group" aria-label="Shipment view">
            <button type="button" onClick={() => changeView(full)}>
              Full journey
            </button>
            {options.map((item) => (
              <button
                key={item.id}
                type="button"
                aria-pressed={variant.id === item.id}
                onClick={() => changeView(item)}
              >
                {item.label}
              </button>
            ))}
          </div>
        )}
        <a
          className="story-skip"
          style={{ opacity: 1 - reveal, visibility: reveal > 0.8 ? 'hidden' : undefined }}
          href="#pipeline"
          onClick={(event) => {
            const distance = wrap.current.offsetHeight - wrap.current.querySelector('.hero').offsetHeight
            if (p < 0.1 && distance > 0) {
              event.preventDefault()
              window.scrollBy({
                top:
                  wrap.current.getBoundingClientRect().top +
                  distance * (combined ? journeyFraction * driveEnd * 0.26 : 0.4) +
                  Math.max(0, wrap.current.querySelector('.hero').offsetHeight - window.innerHeight),
                behavior: 'smooth',
              })
            }
          }}
        >
          <ArrowDown size={14} />
          {p < 0.1 ? 'Follow the shipment' : 'Skip to pipeline'}
        </a>
      </section>
    </div>
  )
}
