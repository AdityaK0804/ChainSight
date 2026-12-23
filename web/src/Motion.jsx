import React, { useEffect, useRef, useState } from 'react'
import { smooth } from './Concepts'
import './motion.css'

// Measure the scene, never intercept wheel, touch or keyboard scrolling.
export function useScene({ pinned = false, rest = 1 } = {}) {
  const ref = useRef(null)
  const [progress, set] = useState(0)
  useEffect(() => {
    const el = ref.current
    const reduced = matchMedia('(prefers-reduced-motion: reduce)')
    let frame = 0,
      previous = 0,
      current = null
    function draw(now) {
      frame = 0
      const box = el.getBoundingClientRect()
      const runway = pinned ? el.offsetHeight - el.firstElementChild.offsetHeight : 0
      const position =
        runway > 0
          ? -box.top / runway
          : pinned
            ? (innerHeight * 0.48 - box.top) / (box.height * 0.68 + innerHeight * 0.26)
            : (innerHeight * 0.92 - box.top) / (innerHeight * 0.58 + box.height * 0.18)
      const target = reduced.matches ? rest : Math.max(0, Math.min(1, position))
      if (current === null || box.bottom < 0 || box.top > innerHeight || reduced.matches) current = target
      const delta = target - current
      if (Math.abs(delta) < 0.0005) current = target
      else {
        current += delta * (1 - Math.exp(-Math.min(now - previous, 45) / 78))
        frame = requestAnimationFrame(draw)
      }
      previous = now
      set(current)
    }
    function update() {
      if (!frame) frame = requestAnimationFrame(draw)
    }
    const observer = new ResizeObserver(update)
    observer.observe(el)
    window.addEventListener('scroll', update, { passive: true })
    window.addEventListener('resize', update)
    reduced.addEventListener('change', update)
    update()
    return () => {
      observer.disconnect()
      cancelAnimationFrame(frame)
      window.removeEventListener('scroll', update)
      window.removeEventListener('resize', update)
      reduced.removeEventListener('change', update)
    }
  }, [pinned, rest])
  return [ref, progress]
}

export function useStages(total, pinned = false) {
  const [ref, progress] = useScene({ pinned, rest: pinned ? 1 : 0 })
  const [manual, setManual] = useState(null)
  const position = manual === null ? Math.max(0, Math.min(total - 1, progress * total - 0.5)) : manual
  const index = Math.round(position)
  useEffect(() => {
    if (manual === null) return
    const start = scrollY
    const resume = () => {
      if (Math.abs(scrollY - start) > innerHeight * 0.52) setManual(null)
    }
    window.addEventListener('scroll', resume, { passive: true })
    return () => window.removeEventListener('scroll', resume)
  }, [manual])
  return { ref, index, position, choose: setManual }
}

function Parcel({ x, y }) {
  return (
    <g transform={`translate(${x} ${y})`} stroke="#643211" strokeWidth="1.2" strokeLinejoin="round">
      <path d="M-15 0v-23l11-6h28v23L13 0Z" fill="#b64a16" />
      <path d="M-15 0v-23h28V0Z" fill="#ec793b" />
      <path d="M-15-23l11-6h28l-11 6Z" fill="#ffad79" />
      <path d="M-4-15v-8l11-6h6L2-23v8" stroke="none" fill="#ffdbb4" />
      <path d="M-11-9h9v6h-9z" fill="white" stroke="none" />
      <path d="M-9-8v4m2-4v4m3-4v4" strokeWidth=".7" />
    </g>
  )
}

export function SortingLine({ position }) {
  const x = 88 + 200 * position
  return (
    <svg className="sorting" viewBox="0 0 990 145" aria-hidden="true">
      <g fill="none" stroke="#a6aaab" strokeWidth="1.4">
        <path d="M26 121H965M26 107H965M82 121l-7 15m65-15 7 15m690-15-7 15m65-15 7 15" />
        {Array.from({ length: 59 }, (_, i) => (
          <circle key={i} cx={32 + i * 16} cy="114" r="4" />
        ))}
      </g>
      <g stroke="#424749" strokeWidth="2" strokeLinejoin="round" fill="white">
        <path d="M49 107V30h88v77h-10V41H59v66z" fill="#dfe2e1" />
        <path d="M69 26v-8h48v8" fill="#c55322" />
        <path d="M67 47h53l8 54H59Z" fill="#ec6c28" stroke="none" opacity=".12" />
        <rect x="226" y="15" width="136" height="62" rx="6" />
        <path d="M241 29v34h105" fill="none" stroke="#c8cbcd" />
        <path
          d="M241 58l21-9 18 6 23-24 20 9 22-18"
          stroke="#cc5726"
          strokeWidth="3"
          fill="none"
          pathLength="1"
          strokeDasharray="1"
          strokeDashoffset={1 - smooth(0.16, 1, position)}
        />
        <path d="M433 107V41l60-25 60 25v66Z" fill="#edeff0" />
        <path d="M427 43l66-28 66 28" stroke="#af4417" strokeWidth="6" fill="none" />
        <path d="M453 107V55h80v52" fill="#606569" />
        <path d="M453 55h80v12h-80zM453 61h80" fill="#eee" />
        <path d="M648 107V32h93v75h-8V41h-77v66z" fill="#dfe2e1" />
        <circle cx="695" cy="31" r="19" fill={position >= 2.85 ? '#146547' : 'white'} />
        <path
          d="M686 31l6 6 12-13"
          stroke={position >= 2.85 ? 'white' : '#9a9c9b'}
          fill="none"
          strokeWidth="3"
        />
        <rect x="838" y="15" width="113" height="64" rx="6" />
        <path d="M838 28h113M846 40h52m-52 9h27m-27 10h58" stroke="#909495" />
        <rect
          x="910"
          y="37"
          width="30"
          height="14"
          rx="4"
          stroke="none"
          fill={position >= 3.8 ? '#df672d' : '#ddd'}
        />
      </g>
      <ellipse cx={x + 4} cy="105" rx="29" ry="3" fill="#222" opacity=".16" />
      <Parcel x={x} y={105} />
    </svg>
  )
}

export function Guardrail() {
  const [ref, p] = useScene()
  const [chosen, choose] = useState(null)
  const qty = chosen ?? Math.round(45 - 10 * smooth(0.35, 0.95, p))
  const remaining = 65 - qty
  const blocked = remaining < 30
  return (
    <div ref={ref} className="guard-demo">
      <div>
        <small>Try a transfer · Example</small>
        <h3>Can WH-B spare {qty} units?</h3>
        <p>WH-B has 65 units and must keep 30. Move the slider to test the reserve.</p>
        <input
          type="range"
          aria-label="Transfer units"
          min="0"
          max="65"
          value={qty}
          onChange={(e) => choose(+e.target.value)}
        />
      </div>
      <div>
        <div className="guard-label">
          <code>WH-B · {remaining} left</code>
          <strong style={{ color: blocked ? 'var(--red)' : 'var(--green)' }}>
            {blocked ? 'Blocked' : 'Reserve met'}
          </strong>
        </div>
        <div className="stock-drawing">
          {Array.from({ length: 65 }, (_, i) => (
            <i
              key={i}
              style={{ background: i >= remaining ? 'var(--line)' : blocked ? 'var(--red)' : 'var(--green)' }}
            />
          ))}
        </div>
        <div className="guard-label">
          <span>0</span>
          <span>30 minimum</span>
          <span>65</span>
        </div>
      </div>
    </div>
  )
}

export function ClosingDock({ Illustration }) {
  const [ref, p] = useScene()
  return (
    <div ref={ref} className="closing-art" aria-hidden="true">
      <Illustration variant="dock" p={p * 0.85} />
    </div>
  )
}
