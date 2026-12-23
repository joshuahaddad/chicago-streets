import { type Table, readArrow } from './arrow.ts'
import { type Query, ApiError, invalidate, withQuery } from './query.ts'
import type {
  Day,
  DayRoute,
  Flag,
  FlagTarget,
  Pattern,
  PatternDetails,
  RunDetails,
  RunId,
  RunRow,
  StopDetails,
} from './types.ts'

type QueryValues = Parameters<typeof withQuery>[1]

/** Describe a JSON endpoint. `fresh` is how long, in ms, an answer can be reused: forever by default. */
export const json = <T>(path: string, query?: QueryValues, fresh?: number): Query<T> => ({
  url: withQuery(path, query),
  read: (response) => response.json() as Promise<T>,
  ...(fresh === undefined ? {} : { fresh }),
})

/** Describe an Arrow IPC endpoint. */
export const arrow = (path: string, query?: QueryValues, fresh?: number): Query<Table> => ({
  url: withQuery(path, query),
  read: readArrow,
  ...(fresh === undefined ? {} : { fresh }),
})

const part = encodeURIComponent
const MINUTE = 60_000

/** The shared endpoints of explorer/DESIGN.md. Hand one to `useApi` or `fetchQuery`. */
export const api = {
  days: () => json<Day[]>('/api/days', {}, MINUTE),
  routes: (day: string) => json<DayRoute[]>(`/api/days/${part(day)}/routes`),
  runs: (day: string, filter: { rt?: string; pid?: number; vid?: string }) =>
    json<RunRow[]>(`/api/days/${part(day)}/runs`, filter),
  pattern: (pid: number, version?: number) => json<Pattern>(`/api/patterns/${pid}`, { version }),
  runDetails: ({ day, vid, stst }: RunId) => json<RunDetails>(`/api/details/run/${part(day)}/${part(vid)}/${stst}`),
  stopDetails: (stpid: string, day?: string) => json<StopDetails>(`/api/details/stop/${part(stpid)}`, { day }),
  patternDetails: (pid: number, day?: string) => json<PatternDetails>(`/api/details/pattern/${pid}`, { day }),
  flags: () => json<Flag[]>('/api/flags', {}, MINUTE),
}

async function write(path: string, init: RequestInit): Promise<Response> {
  const response = await fetch(path, init).catch(() => {
    throw new ApiError(0, 'The API did not answer. Is it running?')
  })
  if (!response.ok) throw new ApiError(response.status, `The API answered ${response.status}, and nothing was saved`)
  return response
}

export async function addFlag(flag: { kind: string; note: string; url: string; target: FlagTarget }): Promise<Flag> {
  const response = await write('/api/flags', {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify(flag),
  })
  invalidate('/api/flags')
  return response.json() as Promise<Flag>
}

export async function deleteFlag(id: string): Promise<void> {
  await write(`/api/flags/${part(id)}`, { method: 'DELETE' })
  invalidate('/api/flags')
}
