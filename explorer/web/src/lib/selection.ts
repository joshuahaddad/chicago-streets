import { useMemo, useSyncExternalStore } from 'react'
import { type Scope, type Selection, formatSelection, parseRunPath, parseSelection, readScope } from './links.ts'
import { toSearch } from './params.ts'
import type { RunId } from './types.ts'
import { getLocation, navigate, subscribe } from './url.ts'

/** Open the details panel on a run, stop or pattern, from anywhere. `null` closes it. */
export function select(selection: Selection | null): void {
  const { path, search } = getLocation()
  const query = new URLSearchParams(search)
  if (selection) query.set('sel', formatSelection(selection))
  else query.delete('sel')
  navigate(path + toSearch(query))
}

export function useSelection(): Selection | null {
  const text = useSyncExternalStore(subscribe, () => new URLSearchParams(getLocation().search).get('sel'))
  return useMemo(() => parseSelection(text), [text])
}

const scopeText = () => {
  const { path, search } = getLocation()
  return JSON.stringify(readScope(path, search))
}

export function useScope(): Scope {
  const text = useSyncExternalStore(subscribe, scopeText)
  return useMemo(() => JSON.parse(text) as Scope, [text])
}

/** The day picked. A view whose `scope` lists `day` is only rendered once there is one. */
export function useDay(): string {
  const { day } = useScope()
  if (!day) throw new Error("useDay needs 'day' in this view's scope (meta.ts)")
  return day
}

/** The run of the Run view's path, or undefined at `/run`. */
export function useRunId(): RunId | undefined {
  const path = useSyncExternalStore(subscribe, () => getLocation().path)
  return useMemo(() => parseRunPath(path), [path])
}

type ScopePatch = { [K in keyof Scope]?: Scope[K] | undefined }

/** Change the day, route or pattern. A new route drops the pattern, unless one is given with it. */
export function setScope(patch: ScopePatch, options?: { replace?: boolean }): void {
  const { path, search } = getLocation()
  const next: ScopePatch = { ...readScope(path, search), ...patch }
  if ('rt' in patch && !('pid' in patch)) next.pid = undefined
  const query = new URLSearchParams(search)
  for (const key of ['day', 'rt', 'pid'] as const) {
    const value = next[key]
    if (value === undefined) query.delete(key)
    else query.set(key, String(value))
  }
  navigate((parseRunPath(path) ? '/run' : path) + toSearch(query), options)
}
