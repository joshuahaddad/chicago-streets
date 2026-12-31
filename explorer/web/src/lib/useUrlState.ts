import { useCallback, useMemo, useSyncExternalStore } from 'react'
import { type Schema, type StateOf, readParams, writeParams } from './params.ts'
import { getLocation, navigate, subscribe } from './url.ts'

export type SetUrlState<S extends Schema> = (
  patch: Partial<StateOf<S>> | ((state: StateOf<S>) => Partial<StateOf<S>>),
  options?: { replace?: boolean },
) => void

export const useLocation = () => useSyncExternalStore(subscribe, getLocation)

/**
 * A view's state, kept in the URL. A change adds a step to the back button; pass
 * `{ replace: true }` for one that comes many times a second. Only a change to these
 * parameters renders the caller again.
 */
export function useUrlState<S extends Schema>(schema: S): [StateOf<S>, SetUrlState<S>] {
  const search = useSyncExternalStore(subscribe, () => {
    const query = new URLSearchParams(getLocation().search)
    const mine = new URLSearchParams()
    for (const key of Object.keys(schema)) {
      const raw = query.get(key)
      if (raw !== null) mine.set(key, raw)
    }
    return mine.toString()
  })
  const state = useMemo(() => readParams(schema, search), [schema, search])
  const setState = useCallback<SetUrlState<S>>(
    (patch, options) => {
      const { path, search: whole } = getLocation()
      const changes = typeof patch === 'function' ? patch(readParams(schema, whole)) : patch
      navigate(path + writeParams(schema, whole, changes), options)
    },
    [schema],
  )
  return [state, setState]
}
