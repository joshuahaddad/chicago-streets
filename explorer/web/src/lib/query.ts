/** A request that can be shared, cached and cancelled. Two queries with one URL are one request. */
export type Query<T> = { url: string; read: (response: Response) => Promise<T>; fresh?: number }

export class ApiError extends Error {
  readonly status: number
  constructor(status: number, message: string) {
    super(message)
    this.name = 'ApiError'
    this.status = status
  }
}

type Entry = {
  promise: Promise<unknown>
  abort: AbortController
  users: number
  value?: unknown
  settledAt?: number
}

const LIMIT = 40
const cache = new Map<string, Entry>()

async function send<T>(query: Query<T>, signal: AbortSignal): Promise<T> {
  let response: Response
  try {
    response = await fetch(query.url, { signal })
  } catch (error) {
    if (signal.aborted) throw error
    throw new ApiError(0, 'The API did not answer. Is it running?')
  }
  if (!response.ok) {
    const body: unknown = await response.json().catch(() => null)
    const detail = body && typeof body === 'object' && 'detail' in body ? body.detail : undefined
    throw new ApiError(
      response.status,
      typeof detail === 'string' ? detail : `The API answered ${response.status} ${response.statusText}`.trim(),
    )
  }
  return query.read(response)
}

function trim() {
  for (const [url, entry] of cache) {
    if (cache.size <= LIMIT) return
    if (entry.users === 0 && entry.settledAt !== undefined) cache.delete(url)
  }
}

const isFresh = (entry: Entry, query: Query<unknown>) =>
  entry.settledAt === undefined || Date.now() - entry.settledAt < (query.fresh ?? Infinity)

function open<T>(query: Query<T>): Entry {
  const known = cache.get(query.url)
  if (known && isFresh(known, query)) {
    cache.delete(query.url)
    cache.set(query.url, known)
    return known
  }
  const abort = new AbortController()
  const entry: Entry = { abort, users: 0, promise: Promise.resolve() }
  entry.promise = send(query, abort.signal).then(
    (value) => {
      entry.value = value
      entry.settledAt = Date.now()
      trim()
      return value
    },
    (error: unknown) => {
      if (cache.get(query.url) === entry) cache.delete(query.url)
      throw error
    },
  )
  entry.promise.catch(() => undefined)
  cache.set(query.url, entry)
  return entry
}

/** The cached value, if the query has one that is still fresh. */
export function peek<T>(query: Query<T>): T | undefined {
  const entry = cache.get(query.url)
  return entry && isFresh(entry, query) ? (entry.value as T | undefined) : undefined
}

/**
 * Start or join a request. `release` drops this caller's interest, and the request is cancelled
 * when nobody else wants it. The cancel waits a tick, so a remount picks the same request up.
 */
export function acquire<T>(query: Query<T>): { promise: Promise<T>; release: () => void } {
  const entry = open(query)
  entry.users += 1
  let held = true
  return {
    promise: entry.promise as Promise<T>,
    release() {
      if (!held) return
      held = false
      entry.users -= 1
      setTimeout(() => {
        if (entry.users > 0 || entry.settledAt !== undefined) return
        if (cache.get(query.url) === entry) cache.delete(query.url)
        entry.abort.abort()
      })
    },
  }
}

/** Fetch outside a component. Aborting the signal gives up this caller's share of the request. */
export async function fetchQuery<T>(query: Query<T>, signal?: AbortSignal): Promise<T> {
  signal?.throwIfAborted()
  const { promise, release } = acquire(query)
  if (!signal) return promise.finally(release)
  const stopped = new Promise<never>((_, reject) => {
    signal.addEventListener('abort', () => reject(signal.reason as Error), { once: true })
  })
  return Promise.race([promise, stopped]).finally(release)
}

const watchers = new Set<(prefix: string) => void>()

/** Drop cached answers whose URL starts with `prefix`, and refetch the ones on screen. */
export function invalidate(prefix: string): void {
  for (const url of cache.keys()) if (url.startsWith(prefix)) cache.delete(url)
  for (const watcher of watchers) watcher(prefix)
}

export function onInvalidate(watcher: (prefix: string) => void): () => void {
  watchers.add(watcher)
  return () => watchers.delete(watcher)
}

type Value = string | number | boolean | null | undefined

/** A URL with its query, leaving out parameters that are missing. */
export function withQuery(path: string, query: Record<string, Value> = {}): string {
  const set = Object.entries(query).filter(([, v]) => v !== undefined && v !== null && v !== '')
  const text = new URLSearchParams(set.map(([k, v]) => [k, String(v)])).toString()
  return text ? `${path}?${text}` : path
}
