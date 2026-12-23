import { CircleAlert, Inbox, LoaderCircle } from 'lucide-react'
import type { ReactNode } from 'react'
import { ApiError } from '@/lib/query'
import type { ApiResult } from '@/lib/useApi'

export function Loading({ label = 'Loading' }: { label?: string }) {
  return (
    <div className="state" role="status">
      <LoaderCircle className="spin" size={18} aria-hidden />
      <p>{label}…</p>
    </div>
  )
}

export function Empty({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="state">
      <Inbox size={20} aria-hidden />
      <p className="state-title">{title}</p>
      {children && <div className="state-text">{children}</div>}
    </div>
  )
}

export function ErrorState({ error, onRetry }: { error: Error; onRetry?: () => void }) {
  const missing = error instanceof ApiError && error.status === 404
  return (
    <div className="state" role="alert">
      <CircleAlert size={20} aria-hidden className={missing ? undefined : 'state-bad'} />
      <p className="state-title">{missing ? 'Not found' : 'That didn’t load'}</p>
      <p className="state-text">{error.message}</p>
      {onRetry && (
        <button type="button" className="btn" onClick={onRetry}>
          Try again
        </button>
      )}
    </div>
  )
}

type AsyncProps<T> = {
  result: ApiResult<T>
  /** What a request is for, as in "Loading runs…". */
  label?: string
  isEmpty?: (data: T) => boolean
  empty?: ReactNode
  children: (data: T) => ReactNode
}

/**
 * Shows a request's loading, error and empty states, and its data through `children`. While a new
 * URL loads, the last data stays up, faded, so nothing jumps.
 */
export function Async<T>({ result, label, isEmpty, empty, children }: AsyncProps<T>) {
  const { status, data, error, stale, reload } = result
  if (status === 'idle') return null
  if (error) return <ErrorState error={error} onRetry={reload} />
  if (data === undefined) return <Loading {...(label ? { label: `Loading ${label}` } : {})} />
  if (isEmpty?.(data)) return empty ?? <Empty title="Nothing here" />
  return (
    <div className={stale ? 'async is-stale' : 'async'} aria-busy={stale}>
      {children(data)}
    </div>
  )
}
