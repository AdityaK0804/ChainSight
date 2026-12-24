import React, { useEffect, useRef } from 'react'
import { CircleCheck, Database, Table2, Bot } from 'lucide-react'
import './comparison.css'
import { Guardrail } from './Motion'

const gaps = [
  [
    'ERP records',
    'An open PO can still show Friday’s delivery while a delay sits in the buyer’s inbox.',
    'Match the message to its PO and separate the 40 units shipping now from the 60 arriving late.',
  ],
  [
    'Spreadsheet planning',
    'Checking donor stock, order minimums and expedited freight by hand takes a fresh calculation after each change.',
    'Compare feasible recovery plans under one budget and stress-test donor inventory before approval.',
  ],
  [
    'Automated suggestions',
    'A plausible transfer can still leave the donor warehouse short.',
    'Block unsafe plans and recheck current inventory and prices when a buyer edits the quantities.',
  ],
]
function Bar({ label, metric, width }) {
  return (
    <div className="proof-bar">
      <div>
        {label}
        <strong>{metric}</strong>
      </div>
      <div className="proof-track">
        <span style={{ width: width + '%' }} />
      </div>
    </div>
  )
}
export default function Comparison() {
  return (
    <section className="chapter gap-check" id="comparison">
      <small>Where Leadlock fits</small>
      <h2>What happens after the purchase order?</h2>
      <Guardrail />
      <div className="gap-grid">
        <div className="gap-head">
          <span>Current workflow</span>
          <span>Where it falls short</span>
          <span>What Leadlock adds</span>
        </div>
        {gaps.map(([name, problem, solution], i) => (
          <div key={name}>
            <h3>
              {React.createElement([Database, Table2, Bot][i])}
              {name}
            </h3>
            <p>{problem}</p>
            <p>
              <CircleCheck />
              <span>With Leadlock</span>
              {solution}
            </p>
          </div>
        ))}
      </div>
    </section>
  )
}

export function Performance() {
  const ref = useRef(null)
  useEffect(() => {
    // Each mobile card enters separately. Rearm only after it fully leaves the viewport.
    const watch = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          if (!entry.isIntersecting) entry.target.classList.remove('playing')
          else if (entry.intersectionRatio >= 0.25) entry.target.classList.add('playing')
        }
      },
      { threshold: [0, 0.25] },
    )
    ref.current.querySelectorAll('article').forEach((card) => watch.observe(card))
    return () => watch.disconnect()
  }, [])
  return (
    <>
      <div ref={ref} className="proof-grid">
        <article>
          <small>Simulation speed</small>
          <strong>24.11×</strong>
          <p>
            Rust PyO3 speedup over Python across 15 paired runs of 10,000 rollouts (Python 3.12, 4 vCPU
            Linux; varies by runtime and CPU).
          </p>
          <Bar label="Python median" metric="629.81 ms" width={100} />
          <Bar label="Rust median" metric="26.22 ms" width={(26.22 / 629.81) * 100} />
        </article>
        <article>
          <small>Offline parser</small>
          <strong>100%</strong>
          <p>
            PO, event, ETA and price matched on the curated 100 and 40-email regression set after tuning.
            Live LLMs were excluded.
          </p>
          <Bar label="Curated injections blocked" metric="8 / 8" width={100} />
          <Bar label="Regression injections blocked" metric="5 / 5" width={100} />
        </article>
        <article>
          <small>Constraint enforcement</small>
          <strong>0 / 99</strong>
          <p>
            Contract violations enforced by design via MILP constraints and critic gate, versus 95/109 for
            the unconstrained heuristic.
          </p>
          <Bar label="Scripted heuristic" metric="95 / 109" width={87.16} />
          <Bar label="Leadlock (by design)" metric="0 / 99" width={0} />
        </article>
      </div>
      <div className="gap-end">
        <p>
          Simulation results describe test conditions. Customer outcomes depend on inventory, demand and
          supplier behavior.
        </p>
      </div>
    </>
  )
}
