import { Check, ChevronDown, X } from 'lucide-react'
import { type KeyboardEvent, type ReactNode, useEffect, useId, useRef, useState } from 'react'

export type Option<T> = { value: T; label: string; note?: string }

type Props<T> = {
  label: string
  options: Option<T>[]
  value: T | undefined
  onChange: (value: T | undefined) => void
  /** Shown when nothing is picked, such as "All routes". */
  placeholder: string
  clearable?: boolean
  disabled?: boolean
  /** Shown in place of the options, for a list still loading or one that failed. */
  message?: ReactNode
}

/** A picker with a filter box, worked by mouse, touch or keyboard. */
export function Combobox<T extends string | number>(props: Props<T>) {
  const { label, options, value, onChange, placeholder, clearable, disabled, message } = props
  const [open, setOpen] = useState(false)
  const [text, setText] = useState('')
  const [active, setActive] = useState(0)
  const root = useRef<HTMLDivElement>(null)
  const button = useRef<HTMLButtonElement>(null)
  const list = useRef<HTMLUListElement>(null)
  const id = useId()

  const wanted = text.trim().toLowerCase()
  const shown = wanted ? options.filter((o) => `${o.label} ${o.note ?? ''}`.toLowerCase().includes(wanted)) : options
  const picked = options.find((o) => o.value === value)

  useEffect(() => {
    if (!open) return
    const away = (event: PointerEvent) => {
      if (!root.current?.contains(event.target as Node)) setOpen(false)
    }
    document.addEventListener('pointerdown', away)
    return () => document.removeEventListener('pointerdown', away)
  }, [open])

  useEffect(() => {
    if (open) list.current?.children[active]?.scrollIntoView({ block: 'nearest' })
  }, [open, active])

  const show = () => {
    setText('')
    setActive(Math.max(0, options.findIndex((o) => o.value === value)))
    setOpen(true)
  }
  const close = () => {
    setOpen(false)
    button.current?.focus()
  }
  const pick = (next: T | undefined) => {
    onChange(next)
    close()
  }
  const onKeyDown = (event: KeyboardEvent) => {
    const move = { ArrowDown: 1, ArrowUp: -1, PageDown: 8, PageUp: -8 }[event.key]
    if (move) {
      event.preventDefault()
      setActive((i) => Math.min(shown.length - 1, Math.max(0, i + move)))
    } else if (event.key === 'Enter') {
      event.preventDefault()
      const option = shown[active]
      if (option) pick(option.value)
    } else if (event.key === 'Escape') {
      event.stopPropagation()
      close()
    } else if (event.key === 'Tab') {
      setOpen(false)
    }
  }

  return (
    <div className="combo" ref={root}>
      <button
        ref={button}
        type="button"
        className="combo-button"
        aria-haspopup="listbox"
        aria-expanded={open}
        disabled={disabled}
        onClick={() => (open ? setOpen(false) : show())}
      >
        <span className="combo-label">{label}</span>
        <span className={picked || value !== undefined ? 'combo-value' : 'combo-value is-empty'}>
          {picked?.label ?? (value === undefined ? placeholder : String(value))}
        </span>
        <ChevronDown size={14} aria-hidden />
      </button>
      {clearable && value !== undefined && (
        <button type="button" className="combo-clear" aria-label={`Clear ${label.toLowerCase()}`} onClick={() => onChange(undefined)}>
          <X size={14} aria-hidden />
        </button>
      )}
      {open && (
        <div className="combo-pop">
          <input
            autoFocus
            role="combobox"
            aria-label={`Find a ${label.toLowerCase()}`}
            aria-expanded
            aria-controls={id}
            aria-activedescendant={shown[active] ? `${id}-${active}` : undefined}
            placeholder={`Find a ${label.toLowerCase()}`}
            value={text}
            onChange={(event) => {
              setText(event.target.value)
              setActive(0)
            }}
            onKeyDown={onKeyDown}
          />
          {message ? (
            <div className="combo-message">{message}</div>
          ) : (
            <ul ref={list} id={id} role="listbox" aria-label={label}>
              {shown.map((option, i) => (
                <li
                  key={option.value}
                  id={`${id}-${i}`}
                  role="option"
                  aria-selected={option.value === value}
                  data-active={i === active || undefined}
                  onPointerMove={() => setActive(i)}
                  onClick={() => pick(option.value)}
                >
                  <Check size={14} aria-hidden className={option.value === value ? undefined : 'is-hidden'} />
                  <span className="combo-option">{option.label}</span>
                  {option.note && <span className="combo-note">{option.note}</span>}
                </li>
              ))}
              {shown.length === 0 && <li className="combo-message">No match</li>}
            </ul>
          )}
        </div>
      )}
    </div>
  )
}
