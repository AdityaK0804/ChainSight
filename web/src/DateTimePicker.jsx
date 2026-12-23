import { useEffect, useId, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { CalendarDays, ChevronDown, ChevronLeft, ChevronRight, Clock3 } from 'lucide-react'
import { useMenuPosition } from './Dropdown'
import './dateTime.css'

const pad = (n) => String(n).padStart(2, '0')
const dayKey = (d) => [d.getFullYear(), pad(d.getMonth() + 1), pad(d.getDate())].join('-')
const display = (d) => d.toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric' })
const shift = (d, days) => new Date(d.getFullYear(), d.getMonth(), d.getDate() + days, 12)

export default function DateTimePicker({ value, onChange, disabled, label, name }) {
  const id = useId()
  const root = useRef(null),
    menu = useRef(null),
    trigger = useRef(null)
  const [open, show] = useState(false)
  const [date, setDate] = useState(new Date())
  const [time, setTime] = useState(['00', '00'])
  useMenuPosition(open, root, menu, show, 306, 430)
  const year = date.getFullYear(),
    month = date.getMonth()
  const first = new Date(year, month, 1, 12)
  const start = shift(first, -((first.getDay() + 6) % 7))
  const today = dayKey(new Date())
  const draft = dayKey(date) + 'T' + time.map(pad).join(':')
  const valid =
    time.every((v, i) => /^\d{1,2}$/.test(v) && Number(v) < (i ? 60 : 24)) &&
    new Date(draft).getHours() === Number(time[0])
  function load(d) {
    setDate(d)
    setTime([pad(d.getHours()), pad(d.getMinutes())])
  }
  function close() {
    show(false)
    trigger.current.focus({ preventScroll: true })
  }
  function moveMonth(delta) {
    const last = new Date(year, month + delta + 1, 0).getDate()
    setDate(new Date(year, month + delta, Math.min(last, date.getDate()), 12))
  }
  useEffect(() => {
    if (!open) return
    menu.current.querySelector('[aria-pressed=true]')?.focus({ preventScroll: true })
    function checkFocus(e) {
      if (!root.current?.contains(e.target) && !menu.current?.contains(e.target)) show(false)
    }
    document.addEventListener('focusin', checkFocus)
    return () => document.removeEventListener('focusin', checkFocus)
  }, [open])
  function navigate(e) {
    const step = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -7, ArrowDown: 7 }[e.key]
    if (!step && !['PageUp', 'PageDown'].includes(e.key)) return
    e.preventDefault()
    if (step) setDate(shift(date, step))
    else moveMonth(e.key === 'PageUp' ? -1 : 1)
    requestAnimationFrame(() => menu.current?.querySelector('[aria-pressed=true]')?.focus())
  }
  return (
    <span className="picker picker-field date-picker" ref={root}>
      <input type="hidden" name={name} value={value || ''} disabled={disabled} />
      <button
        ref={trigger}
        type="button"
        disabled={disabled}
        aria-label={label}
        aria-describedby={id + '-value'}
        aria-expanded={open}
        aria-haspopup="dialog"
        aria-controls={open ? id : undefined}
        onClick={() => {
          load(value ? new Date(value) : new Date())
          show(!open)
        }}
      >
        <CalendarDays />
        <span id={id + '-value'} className={value ? '' : 'muted'}>
          {value ? display(new Date(value)) + ' · ' + value.slice(11, 16) : 'Select date and time'}
        </span>
        <ChevronDown />
      </button>
      {open &&
        createPortal(
          <div
            ref={menu}
            id={id}
            className="picker-menu date-menu"
            role="dialog"
            aria-label={label}
            onKeyDown={(e) => {
              if (e.key === 'Escape') {
                e.preventDefault()
                e.stopPropagation()
                close()
              }
              if (e.key === 'Enter' && e.target.tagName === 'INPUT') {
                e.preventDefault()
                if (valid) {
                  onChange(draft)
                  close()
                }
              }
            }}
          >
            <div className="date-heading">
              <button type="button" aria-label="Previous month" onClick={() => moveMonth(-1)}>
                <ChevronLeft />
              </button>
              <strong aria-live="polite">
                {date.toLocaleDateString('en-GB', { month: 'long', year: 'numeric' })}
              </strong>
              <button type="button" aria-label="Next month" onClick={() => moveMonth(1)}>
                <ChevronRight />
              </button>
            </div>
            <div className="date-grid" onKeyDown={navigate}>
              {['Mo', 'Tu', 'We', 'Th', 'Fr', 'Sa', 'Su'].map((d) => (
                <span key={d}>{d}</span>
              ))}
              {Array.from({ length: 42 }, (_, i) => {
                const d = shift(start, i),
                  key = dayKey(d),
                  selected = key === dayKey(date)
                return (
                  <button
                    type="button"
                    key={key}
                    aria-label={display(d)}
                    aria-current={today === key ? 'date' : undefined}
                    aria-pressed={selected}
                    tabIndex={selected ? 0 : -1}
                    data-outside={d.getMonth() !== month}
                    onClick={() => setDate(d)}
                  >
                    {d.getDate()}
                  </button>
                )
              })}
            </div>
            <div className="date-clock">
              <Clock3 />
              Local time
              {time.map((v, i) => (
                <span key={i}>
                  {i === 1 && ':'}
                  <input
                    aria-label={i ? 'Minutes' : 'Hours'}
                    inputMode="numeric"
                    maxLength={2}
                    value={v}
                    onFocus={(e) => e.target.select()}
                    onChange={(e) => {
                      const text = e.target.value
                      if (/^\d{0,2}$/.test(text)) setTime(time.map((t, j) => (j === i ? text : t)))
                    }}
                    onBlur={() => {
                      if (v) setTime(time.map(pad))
                    }}
                  />
                </span>
              ))}
              <button type="button" onClick={() => load(new Date())}>
                Now
              </button>
            </div>
            {!valid && <small role="alert">Enter a valid local time in 24-hour format.</small>}
            <div className="date-actions">
              <button
                type="button"
                onClick={() => {
                  onChange('')
                  close()
                }}
              >
                Clear
              </button>
              <button type="button" onClick={close}>
                Cancel
              </button>
              <button
                type="button"
                className="primary"
                disabled={!valid}
                onClick={() => {
                  onChange(draft)
                  close()
                }}
              >
                Apply
              </button>
            </div>
          </div>,
          root.current.closest('dialog') || document.body,
        )}
    </span>
  )
}
