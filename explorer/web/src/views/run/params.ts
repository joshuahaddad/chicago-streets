import { json } from '@/lib/api'
import { formatRunId } from '@/lib/links'
import { defineParams, p } from '@/lib/params'
import type { RunId } from '@/lib/types'
import type { NearAnswer, RunAnswer } from './model'

export const runParams = defineParams({
  /** The pinned ping, by its epoch ms, or the pinned stop, as `stpid.visit`. */
  ping: p.num(),
  stop: p.str(),
  list: p.oneOf(['stops', 'dropped'], 'stops'),
  x: p.range(),
  y: p.range(),
  cam: p.camera(),
})

export const finderParams = defineParams({
  only: p.oneOf(['all', 'patterns', 'one', 'unlabelled', 'withdrawn', 'late'], 'all'),
  by: p.str('dropped'),
  asc: p.bool(),
})

const path = (run: RunId) => `/api/run/${formatRunId(run)}`

export const runApi = {
  run: (run: RunId) => json<RunAnswer>(path(run)),
  near: (run: RunId) => json<NearAnswer>(`${path(run)}/near`),
}

/** A link to another run in this view. The details panel stays open if it was. */
export function runHref(run: RunId, rt: string, withPanel: boolean): string {
  const id = formatRunId(run)
  return `/run/${id}?rt=${encodeURIComponent(rt)}${withPanel ? `&sel=run:${id}` : ''}`
}
