import { Check, Copy, Trash2 } from 'lucide-react'
import { useEffect, useMemo, useState } from 'react'
import { findView } from '@/app/registry'
import { api, deleteFlag } from '@/lib/api'
import { defineParams, p } from '@/lib/params'
import { formatDateTime } from '@/lib/time'
import type { Flag } from '@/lib/types'
import { useApi } from '@/lib/useApi'
import { useUrlState } from '@/lib/useUrlState'
import { Async, Empty } from '@/ui/Async'
import { Link } from '@/ui/Link'
import { View } from '@/ui/View'
import { Segmented } from '@/ui/controls'
import styles from './flags.module.css'
import { targetName, toMarkdown } from './markdown'

const params = defineParams({ kind: p.str('all') })
const NO_FLAGS: Flag[] = []

const capital = (text: string) => text.charAt(0).toUpperCase() + text.slice(1)

/** Copy text, also where the page isn't on https and the browser has no clipboard API. */
async function copy(text: string): Promise<boolean> {
  if (window.isSecureContext) {
    try {
      await navigator.clipboard.writeText(text)
      return true
    } catch {
      // Refused, so try the older way.
    }
  }
  const area = document.createElement('textarea')
  area.value = text
  area.className = 'sr-only'
  document.body.append(area)
  area.select()
  const done = document.execCommand('copy')
  area.remove()
  return done
}

function CopyButton({ flags }: { flags: Flag[] }) {
  const [state, setState] = useState<'ready' | 'copied' | 'failed'>('ready')
  useEffect(() => {
    if (state === 'ready') return
    const timer = setTimeout(() => setState('ready'), 2500)
    return () => clearTimeout(timer)
  }, [state])
  return (
    <button type="button" className="btn" disabled={flags.length === 0} onClick={async () => setState((await copy(toMarkdown(flags))) ? 'copied' : 'failed')}>
      {state === 'copied' ? <Check size={14} aria-hidden /> : <Copy size={14} aria-hidden />}
      <span aria-live="polite">
        {state === 'copied' ? 'Copied' : state === 'failed' ? 'The browser didn’t allow it' : `Copy ${flags.length} as Markdown`}
      </span>
    </button>
  )
}

function Row({ flag }: { flag: Flag }) {
  const [state, setState] = useState<'kept' | 'asking' | 'deleting' | { error: string }>('kept')
  const remove = async () => {
    setState('deleting')
    try {
      await deleteFlag(flag.id)
    } catch (error) {
      setState({ error: error instanceof Error ? error.message : 'It wasn’t deleted' })
    }
  }
  const view = findView(flag.url.split('?')[0]!)
  return (
    <tr>
      <td className={styles.when}>{formatDateTime(flag.created_at)}</td>
      <td className={styles.kind}>{capital(flag.kind)}</td>
      <td className={styles.note}>{flag.note || <span className="muted">No note</span>}</td>
      <td className={styles.target}>
        <Link href={flag.url}>{targetName(flag.target)}</Link>
        {view && flag.target.type !== 'other' && <span className="muted"> in {view.label}</span>}
      </td>
      <td className={styles.actions}>
        {state === 'kept' ? (
          <button type="button" className="icon-btn" aria-label="Delete this flag" title="Delete" onClick={() => setState('asking')}>
            <Trash2 size={15} aria-hidden />
          </button>
        ) : (
          <div className={styles.confirm}>
            {typeof state === 'object' && (
              <span className="form-error" role="alert">
                {state.error}
              </span>
            )}
            <button type="button" className="btn btn-quiet" onClick={() => setState('kept')}>
              Keep
            </button>
            <button type="button" className={`btn ${styles.delete}`} disabled={state === 'deleting'} onClick={remove} autoFocus>
              Delete
            </button>
          </div>
        )}
      </td>
    </tr>
  )
}

export default function Flags() {
  const [{ kind }, set] = useUrlState(params)
  const result = useApi(api.flags())
  const all = result.data ?? NO_FLAGS
  const kinds = useMemo(() => {
    const counts = new Map<string, number>()
    for (const flag of all) counts.set(flag.kind, (counts.get(flag.kind) ?? 0) + 1)
    return [...counts].toSorted(([a, m], [b, n]) => n - m || a.localeCompare(b))
  }, [all])
  // A kind whose last flag is gone shows them all again.
  const chosen = kinds.some(([name]) => name === kind) ? kind : 'all'
  const shown = useMemo(() => (chosen === 'all' ? all : all.filter((flag) => flag.kind === chosen)), [all, chosen])
  const toolbar = all.length > 0 && (
    <>
      <Segmented
        label="Kind"
        value={chosen}
        options={[
          { value: 'all', label: `All ${all.length}` },
          ...kinds.map(([name, count]) => ({ value: name, label: `${capital(name)} ${count}` })),
        ]}
        onChange={(next) => set({ kind: next })}
      />
      <span className="spacer" />
      <CopyButton flags={shown} />
    </>
  )
  return (
    <View layout="scroll" toolbar={toolbar}>
      <Async
        result={result}
        label="flags"
        isEmpty={(flags) => flags.length === 0}
        empty={<Empty title="No flags yet">Press Flag at the top of any view, or in a run’s, stop’s or pattern’s details, to mark what you see.</Empty>}
      >
        {() => (
          <table className={styles.flags}>
            <thead>
              <tr>
                <th>When</th>
                <th>Kind</th>
                <th>Note</th>
                <th>Points at</th>
                <th>
                  <span className="sr-only">Delete</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {shown.map((flag) => (
                <Row key={flag.id} flag={flag} />
              ))}
            </tbody>
          </table>
        )}
      </Async>
    </View>
  )
}
