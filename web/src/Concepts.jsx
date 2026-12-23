import React, { useState } from 'react'
import { Brand, Link } from './shared'
import { ArrowRight, ArrowLeft } from 'lucide-react'
import Freight from './Freight'
import Dock from './Dock'
import Dispatch from './Dispatch'
import './concepts.css'

export const options = [
  {
    id: 'angle',
    label: 'Isometric',
    title: 'Inside the shipment',
    description: 'Follow a supplier delay through risk checks and buyer approval.',
    steps: ['Delay flagged', 'Plan checked', 'Approval required'],
  },
  {
    id: 'dock',
    label: 'Front view',
    title: 'At the receiving dock',
    description: 'Open the doors and unload a partial shipment into warehouse inventory.',
    steps: ['Expected · 100', 'Unloading · 40', 'Received · 40 / 100'],
  },
  {
    id: 'truck',
    label: 'Truck',
    title: 'From yard to road',
    description: 'Lower a container onto a trailer and follow the dispatch update.',
    steps: ['Awaiting pickup', 'Loaded · 40 units', 'In transit · 40 units'],
  },
]
export function smooth(a, b, value) {
  const t = Math.min(1, Math.max(0, (value - a) / (b - a)))
  return t * t * (3 - 2 * t)
}
export function Illustration({ variant, p }) {
  if (variant === 'dock') return <Dock progress={p} />
  if (variant === 'truck') return <Dispatch progress={p} />
  return <Freight opening={smooth(0.2, 0.45, p) - smooth(0.72, 0.94, p)} />
}
export function Concepts() {
  const [progress, seek] = useState(58)
  return (
    <main className="concepts">
      <header>
        <Brand />
        <Link to="/">
          <ArrowLeft size={15} />
          Back to Leadlock
        </Link>
      </header>
      <section>
        <h1>One shipment, three views.</h1>
        <p>Drag the timeline to compare the motion, or open a view to try it on the homepage.</p>
        <div className="concept-timeline">
          <span>Start</span>
          <input
            aria-label="Shipment progress"
            type="range"
            min="0"
            max="100"
            value={progress}
            onChange={(e) => seek(Number(e.target.value))}
          />
          <span>Finish</span>
        </div>
        <div className="concept-grid">
          {options.map(({ id, title, label, description, steps }, index) => (
            <Link key={id} to={'/?hero=' + id}>
              <div className="concept-top">
                <span>
                  0{index + 1} / {label}
                </span>
                <ArrowRight size={18} />
              </div>
              <div className="concept-art">
                <Illustration variant={id} p={progress / 100} />
              </div>
              <small>{steps[progress < 49 ? 0 : progress < 76 ? 1 : 2]}</small>
              <h2>{title}</h2>
              <p>{description}</p>
            </Link>
          ))}
        </div>
      </section>
    </main>
  )
}
