import { useCallback, useEffect, useReducer, useState } from 'react'
import { type Query, acquire, invalidate, onInvalidate, peek } from './query.ts'

export type ApiResult<T> = {
  status: 'idle' | 'loading' | 'ready' | 'error'
  /** The answer. While a new URL loads this is still the last one, with `stale` true. */
  data: T | undefined
  error: Error | undefined
  stale: boolean
  reload: () => void
}

type Settled<T> = { url: string; round: number; data?: T; error?: Error }

/** Fetch what a query describes, again whenever its URL changes. Pass `null` to wait. */
export function useApi<T>(query: Query<T> | null, { keep = true }: { keep?: boolean } = {}): ApiResult<T> {
  const [settled, setSettled] = useState<Settled<T>>()
  const [round, bump] = useReducer((n: number) => n + 1, 0)
  const url = query?.url

  useEffect(() => {
    if (!query) return
    let live = true
    const { promise, release } = acquire(query)
    promise.then(
      (data) => live && setSettled({ url: query.url, round, data }),
      (error: Error) => live && setSettled((last) => ({ url: query.url, round, error, ...(last?.data === undefined ? {} : { data: last.data }) })),
    )
    return () => {
      live = false
      release()
    }
    // oxlint-disable-next-line react/exhaustive-deps -- the URL is the query's identity
  }, [url, round])

  useEffect(() => onInvalidate((prefix) => url?.startsWith(prefix) && bump()), [url])
  const reload = useCallback(() => {
    if (url) invalidate(url)
  }, [url])

  if (!query) return { status: 'idle', data: undefined, error: undefined, stale: false, reload }
  if (settled?.url === url && settled?.round === round) {
    if (settled?.error) return { status: 'error', data: undefined, error: settled.error, stale: false, reload }
    return { status: 'ready', data: settled?.data, error: undefined, stale: false, reload }
  }
  const cached = peek(query)
  if (cached !== undefined) return { status: 'ready', data: cached, error: undefined, stale: false, reload }
  const last = keep ? settled?.data : undefined
  return { status: 'loading', data: last, error: undefined, stale: last !== undefined, reload }
}
