import { toSearch } from './params.ts'
import type { FlagTarget, RunId } from './types.ts'

export type Selection =
  | ({ type: 'run' } & RunId)
  | { type: 'stop'; stpid: string }
  | { type: 'pattern'; pid: number }

/** `2026-12-17/8270/56430`, the run id of explorer/DESIGN.md. */
export const formatRunId = ({ day, vid, stst }: RunId): string => `${day}/${vid}/${stst}`

export function parseRunId(text: string): RunId | undefined {
  const [day, vid, stst, ...rest] = text.split('/')
  const seconds = Number(stst)
  if (!day || !vid || !stst || rest.length > 0 || !Number.isFinite(seconds)) return undefined
  return /^\d{4}-\d{2}-\d{2}$/.test(day) ? { day, vid, stst: seconds } : undefined
}

export function formatSelection(selection: Selection): string {
  switch (selection.type) {
    case 'run':
      return `run:${formatRunId(selection)}`
    case 'stop':
      return `stop:${selection.stpid}`
    case 'pattern':
      return `pattern:${selection.pid}`
  }
}

export function parseSelection(text: string | null): Selection | null {
  const [, type, id] = text?.match(/^(run|stop|pattern):(.+)$/) ?? []
  if (!id) return null
  if (type === 'stop') return { type, stpid: id }
  if (type === 'pattern') return Number.isInteger(Number(id)) ? { type, pid: Number(id) } : null
  const run = parseRunId(id)
  return run ? { type: 'run', ...run } : null
}

/** What a flag on this selection points at. */
export const flagTarget = (selection: Selection): FlagTarget => ({
  type: selection.type,
  id: formatSelection(selection).slice(selection.type.length + 1),
})

/** The day, route and pattern picked in the context bar. */
export type Scope = { day?: string; rt?: string; pid?: number }

const runPath = /^\/run\/([^/]+\/[^/]+\/[^/]+)\/?$/

/** The run a `/run/…` path names. */
export const parseRunPath = (path: string): RunId | undefined => {
  const id = runPath.exec(path)?.[1]
  return id ? parseRunId(decodeURIComponent(id)) : undefined
}

export function readScope(path: string, search: string): Scope {
  const query = new URLSearchParams(search)
  const day = parseRunPath(path)?.day ?? query.get('day')
  const rt = query.get('rt')
  const pid = Number(query.get('pid'))
  return { ...(day ? { day } : {}), ...(rt ? { rt } : {}), ...(pid ? { pid } : {}) }
}

/** A link to a view that carries the shared state, plus any of that view's own parameters. */
export function viewHref(
  view: string,
  { sel, params, ...scope }: Scope & { sel?: Selection | null; params?: Record<string, string | number> } = {},
): string {
  const query = new URLSearchParams()
  const isRunPage = view === 'run' && sel?.type === 'run'
  if (scope.day && !isRunPage) query.set('day', scope.day)
  if (scope.rt) query.set('rt', scope.rt)
  if (scope.pid) query.set('pid', String(scope.pid))
  if (sel) query.set('sel', formatSelection(sel))
  for (const [key, value] of Object.entries(params ?? {})) query.set(key, String(value))
  return `/${view}${isRunPage ? `/${formatRunId(sel)}` : ''}${toSearch(query)}`
}
