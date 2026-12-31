import { json } from '@/lib/api'
import { formatRunId } from '@/lib/links'
import { defineParams, p } from '@/lib/params'
import type { RunId } from '@/lib/types'
import type { CtaAnswer } from './forecast'
import type { NearAnswer, RunAnswer } from './model'

/** The first day CTA's predictions are stored for. */
export const FIRST_CTA_DAY = '2026-12-19'

export const runParams = defineParams({
  /** The pinned ping, by its epoch ms, or the pinned stop, as `stpid.visit`. */
  ping: p.num(),
  stop: p.str(),
  list: p.oneOf(['stops', 'dropped'], 'stops'),
  x: p.range(),
  y: p.range(),
  cam: p.camera(),
  /** CTA's forecasts, once asked for, and the chosen one by when it was made. */
  cta: p.bool(),
  ask: p.num(),
})

export const finderParams = defineParams({
  only: p.oneOf(['all', 'patterns', 'one', 'unlabelled', 'withdrawn', 'late'], 'all'),
  by: p.str('dropped'),
  asc: p.bool(),
})

const path = (run: RunId) => `/api/run/${formatRunId(run)}`

export const runApi = {
  run: (run: RunId) => json<RunAnswer>(path(run)),
  cta: (run: RunId) => json<CtaAnswer>(`${path(run)}/cta`),
  near: (run: RunId) => json<NearAnswer>(`${path(run)}/near`),
}

type Kept = { withPanel?: boolean; cta?: boolean }

/** A link to a run, with the details panel or CTA's forecasts still open if they were. */
export function runHref(run: RunId, rt: string, { withPanel = false, cta = false }: Kept = {}): string {
  const id = formatRunId(run)
  const forecasts = cta && run.day >= FIRST_CTA_DAY
  return `/run/${id}?rt=${encodeURIComponent(rt)}${withPanel ? `&sel=run:${id}` : ''}${forecasts ? '&cta=1' : ''}`
}
