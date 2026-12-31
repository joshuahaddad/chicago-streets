import { Check, Flag } from 'lucide-react'
import { type FormEvent, useEffect, useId, useRef, useState } from 'react'
import { addFlag } from '@/lib/api'
import type { FlagTarget } from '@/lib/types'
import { currentUrl } from '@/lib/url'

const KINDS = ['Bad label', 'Stale ping', 'Wrong pattern', 'Missing data', 'Odd behaviour', 'Other']

/** A button that saves a flag on something: a kind, a note, and the URL as it is now. */
export function FlagButton({ target, label = 'Flag' }: { target: FlagTarget; label?: string }) {
  const [open, setOpen] = useState(false)
  const [kind, setKind] = useState(KINDS[0]!)
  const [note, setNote] = useState('')
  const [state, setState] = useState<'editing' | 'saving' | 'saved' | { error: string }>('editing')
  const root = useRef<HTMLDivElement>(null)
  const button = useRef<HTMLButtonElement>(null)
  const id = useId()

  useEffect(() => {
    if (!open) return
    const away = (event: PointerEvent) => {
      if (!root.current?.contains(event.target as Node)) setOpen(false)
    }
    document.addEventListener('pointerdown', away)
    return () => document.removeEventListener('pointerdown', away)
  }, [open])

  useEffect(() => {
    if (state !== 'saved') return
    const timer = setTimeout(() => setState('editing'), 2500)
    return () => clearTimeout(timer)
  }, [state])

  const close = () => {
    setOpen(false)
    button.current?.focus()
  }

  const save = async (event: FormEvent) => {
    event.preventDefault()
    setState('saving')
    try {
      await addFlag({ kind: kind.toLowerCase(), note: note.trim(), url: currentUrl(), target })
      setNote('')
      setState('saved')
      close()
    } catch (error) {
      setState({ error: error instanceof Error ? error.message : 'Nothing was saved' })
    }
  }

  return (
    <div
      className="flag"
      ref={root}
      onKeyDown={(event) => {
        if (event.key !== 'Escape' || !open) return
        event.preventDefault()
        event.stopPropagation()
        close()
      }}
    >
      <button ref={button} type="button" className="btn" aria-expanded={open} onClick={() => setOpen(!open)}>
        {state === 'saved' ? <Check size={14} aria-hidden /> : <Flag size={14} aria-hidden />}
        {state === 'saved' ? 'Flagged' : label}
      </button>
      <span role="status" className="sr-only">
        {state === 'saved' ? 'Flag saved' : ''}
      </span>
      {open && (
        <form className="flag-pop" onSubmit={save} aria-label={label}>
          <fieldset>
            <legend>What’s wrong?</legend>
            {KINDS.map((option) => (
              <label key={option} className="chip-choice">
                <input type="radio" name={`${id}-kind`} value={option} checked={kind === option} onChange={() => setKind(option)} />
                {option}
              </label>
            ))}
          </fieldset>
          <label className="field">
            Note
            <textarea rows={3} value={note} onChange={(event) => setNote(event.target.value)} autoFocus />
          </label>
          {typeof state === 'object' && (
            <p className="form-error" role="alert">
              {state.error}
            </p>
          )}
          <div className="form-actions">
            <button type="button" className="btn btn-quiet" onClick={close}>
              Cancel
            </button>
            <button type="submit" className="btn btn-primary" disabled={state === 'saving'}>
              Save flag
            </button>
          </div>
        </form>
      )}
    </div>
  )
}
