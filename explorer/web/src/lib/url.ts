/**
 * The address bar as a store. Reads come from memory, so a scrub at 60 updates a second renders at
 * once, while the address bar itself is written at most every 400 ms: Safari throws once a page
 * calls history.replaceState more than 100 times in 30 seconds.
 */
export type Location = { path: string; search: string }

const FLUSH_MS = 400

const read = (): Location => ({ path: window.location.pathname, search: window.location.search })

let current = read()
let pending: ReturnType<typeof setTimeout> | undefined
const listeners = new Set<() => void>()

export const getLocation = (): Location => current

export function subscribe(listener: () => void): () => void {
  listeners.add(listener)
  return () => listeners.delete(listener)
}

function flush() {
  if (pending === undefined) return
  clearTimeout(pending)
  pending = undefined
  window.history.replaceState(null, '', current.path + current.search)
}

/** Go to a path with its query. `replace` keeps the back button where it was, for scrubbing. */
export function navigate(to: string, { replace = false } = {}): void {
  const url = new URL(to, window.location.origin)
  const next = { path: url.pathname, search: url.search }
  if (next.path === current.path && next.search === current.search) return
  if (replace) {
    current = next
    pending ??= setTimeout(flush, FLUSH_MS)
  } else {
    flush()
    current = next
    window.history.pushState(null, '', current.path + current.search)
  }
  for (const listener of listeners) listener()
}

/** The path and query with every update written. Holds no host, so it can be stored. */
export function currentUrl(): string {
  flush()
  return current.path + current.search
}

window.addEventListener('popstate', () => {
  clearTimeout(pending)
  pending = undefined
  current = read()
  for (const listener of listeners) listener()
})
window.addEventListener('pagehide', flush)
