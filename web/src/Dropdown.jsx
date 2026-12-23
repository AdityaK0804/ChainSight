import { useId, useLayoutEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { Check, ChevronDown, ListFilter } from 'lucide-react'
import './dropdown.css'

export function StatusFilter({ rows, statuses = [], label, value, onChange }) {
  const counts = new Map(statuses.map((status) => [status, 0]))
  for (const { status } of rows) counts.set(status, (counts.get(status) || 0) + 1)
  const options = [
    { value: '', label: 'All statuses', count: rows.length },
    ...Array.from(counts, ([status, count]) => ({
      value: status,
      label: status.replaceAll('_', ' ').replace(/^./, (c) => c.toUpperCase()),
      count,
    })),
  ]
  return <Dropdown filter label={label} value={value} options={options} onChange={onChange} />
}

// Place menus above scrolling tables and inside the active dialog's focus boundary.
export function useMenuPosition(open, root, menu, close, widthMin = 226, heightMax = 340) {
  useLayoutEffect(() => {
    if (!open) return
    const panel = menu.current
    const anchor = root.current
    const dialog = anchor.closest('dialog')
    function position(event) {
      if (event?.target === panel) return
      const rect = anchor.getBoundingClientRect()
      const viewport = window.visualViewport
      const top = viewport?.offsetTop || 0
      const bottom = top + (viewport?.height || innerHeight)
      const bounds = dialog?.getBoundingClientRect()
      if (
        rect.bottom < Math.max(top, bounds?.top ?? top) ||
        rect.top > Math.min(bottom, bounds?.bottom ?? bottom)
      ) {
        close(false)
        return
      }
      const below = bottom - rect.bottom - 16,
        above = rect.top - top - 16
      const width = Math.min(Math.max(rect.width, widthMin), document.documentElement.clientWidth - 20)
      panel.style.width = width + 'px'
      const flip = below < Math.min(heightMax, panel.scrollHeight + 2) && above > below
      panel.style.maxHeight = Math.min(heightMax, Math.max(70, flip ? above : below)) + 'px'
      panel.style.left =
        Math.max(10, Math.min(rect.left, document.documentElement.clientWidth - width - 10)) + 'px'
      panel.style.top = (flip ? rect.top - panel.offsetHeight - 7 : rect.bottom + 7) + 'px'
    }
    function outside(event) {
      if (!anchor.contains(event.target) && !panel.contains(event.target)) close(false)
    }
    position()
    const observer = new ResizeObserver(() => position())
    observer.observe(anchor)
    observer.observe(panel)
    document.addEventListener('pointerdown', outside)
    window.addEventListener('scroll', position, true)
    window.addEventListener('resize', position)
    window.visualViewport?.addEventListener('resize', position)
    return () => {
      observer.disconnect()
      document.removeEventListener('pointerdown', outside)
      window.removeEventListener('scroll', position, true)
      window.removeEventListener('resize', position)
      window.visualViewport?.removeEventListener('resize', position)
    }
  }, [open, root, menu, close, widthMin, heightMax])
}

export default function Dropdown({
  label,
  options,
  value,
  onChange,
  editable = false,
  filter = false,
  disabled = false,
  ...props
}) {
  const id = useId()
  const root = useRef(null),
    trigger = useRef(null),
    menu = useRef(null)
  const [expanded, show] = useState(false)
  const [active, focus] = useState(-1)
  const [query, search] = useState('')
  const open = expanded && !disabled
  const selected = options.find((o) => o.value === value)
  const matches = query
    ? options.filter((o) => (o.label + ' ' + (o.detail || '')).toLowerCase().includes(query.toLowerCase()))
    : options
  useMenuPosition(open, root, menu, show)
  useLayoutEffect(() => {
    const panel = menu.current
    const row = panel?.children[active]
    if (!row) return
    if (row.offsetTop < panel.scrollTop) panel.scrollTop = row.offsetTop - 6
    else if (row.offsetTop + row.offsetHeight > panel.scrollTop + panel.clientHeight)
      panel.scrollTop = row.offsetTop + row.offsetHeight - panel.clientHeight + 6
  }, [active, open])
  function expand() {
    search('')
    focus(editable ? -1 : options.indexOf(selected))
    show(true)
  }
  function choose(option) {
    if (!option || option.disabled) return
    onChange(option.value)
    show(false)
    trigger.current.focus({ preventScroll: true })
  }
  function keydown(event) {
    const key = event.key
    if (event.nativeEvent.isComposing || event.ctrlKey || event.metaKey) return
    if (key === 'Tab') {
      show(false)
      return
    }
    if (key === 'Escape' && open) {
      event.preventDefault()
      event.stopPropagation()
      show(false)
      return
    }
    if (key === 'Enter' || (!editable && key === ' ')) {
      if (editable && !open) return
      event.preventDefault()
      if (!open) expand()
      else if (matches[active]) choose(matches[active])
      else show(false)
      return
    }
    const list = open ? matches : options
    const enabled = list.map((o, i) => (o.disabled ? -1 : i)).filter((i) => i >= 0)
    let next
    if (key === 'ArrowDown' || key === 'ArrowUp') {
      const down = key === 'ArrowDown'
      const index = enabled.indexOf(active)
      if (!open && !editable && enabled.includes(options.indexOf(selected))) next = options.indexOf(selected)
      else if (!open || index < 0) next = down ? enabled[0] : enabled.at(-1)
      else next = enabled[(index + (down ? 1 : -1) + enabled.length) % enabled.length]
    } else if (editable) return
    else if (key === 'Home') next = enabled[0]
    else if (key === 'End') next = enabled.at(-1)
    else if (key.length === 1 && !event.altKey) {
      const from = open ? active + 1 : 0
      next = [...enabled.filter((i) => i >= from), ...enabled.filter((i) => i < from)].find((i) =>
        list[i].label.toLowerCase().startsWith(key.toLowerCase()),
      )
    } else return
    event.preventDefault()
    if (!open) search('')
    show(true)
    focus(next ?? -1)
  }
  const common = {
    ...props,
    ref: trigger,
    disabled,
    role: 'combobox',
    'aria-label': label,
    'aria-controls': open ? id : undefined,
    'aria-expanded': open,
    'aria-activedescendant': open && matches[active] ? id + '-' + active : undefined,
    onBlur: () => show(false),
    onKeyDown: keydown,
    onClick: () => (open ? show(false) : expand()),
  }
  return (
    <span
      ref={root}
      className={'picker ' + (filter ? 'picker-filter' : editable ? 'picker-input' : 'picker-field')}
    >
      {editable ? (
        <>
          <input
            {...common}
            value={value}
            autoComplete="off"
            aria-autocomplete="list"
            onChange={(e) => {
              onChange(e.target.value)
              search(e.target.value.trim())
              focus(-1)
              show(true)
            }}
          />
          <ChevronDown />
        </>
      ) : (
        <button {...common} type="button" data-filtered={filter && !!value}>
          {filter && <ListFilter />}
          <span>{selected?.label ?? value}</span>
          <ChevronDown />
        </button>
      )}
      {open &&
        createPortal(
          <div
            ref={menu}
            className={'picker-menu' + (filter ? ' with-counts' : '')}
            role="listbox"
            id={id}
            aria-label={label}
            onMouseDown={(e) => e.preventDefault()}
          >
            {matches.map((option, i) => (
              <div
                key={option.value}
                role="option"
                id={id + '-' + i}
                aria-disabled={!!option.disabled}
                aria-selected={option.value === value}
                data-active={i === active}
                onPointerMove={(event) => {
                  if (event.pointerType === 'mouse' && !option.disabled) focus(i)
                }}
                onClick={() => choose(option)}
              >
                {(filter || option.status) && <i data-state={option.value} />}
                <span>
                  {option.label}
                  {option.detail && <small>{option.detail}</small>}
                </span>
                {filter && <span className="picker-count">{option.count}</span>}
                {option.value === value && <Check size={15} />}
              </div>
            ))}
            {!matches.length && <div className="picker-empty">No matching records</div>}
          </div>,
          root.current.closest('dialog') || document.body,
        )}
    </span>
  )
}
