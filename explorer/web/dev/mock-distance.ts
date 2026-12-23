/** Made-up answers for the Time-space view and for Compare's list of patterns. Compare's other endpoints have none. */
import { tableFromArrays, tableToIPC } from 'apache-arrow'
import type { Pattern, RunRow } from '../src/lib/types.ts'

const STEP_S = 60
const RIDE_S = 2700

type Mock = { days: string[]; patterns: Pattern[]; runs: (day: string) => RunRow[] }

const stream = (columns: Record<string, unknown[]>) => tableToIPC(tableFromArrays(columns), 'stream')

/** Turn rows into the columns of an Arrow answer. */
function arrowOf<T extends Record<string, unknown>>(rows: T[]): Uint8Array {
  return stream(Object.fromEntries(Object.keys(rows[0]!).map((key) => [key, rows.map((row) => row[key])])))
}

function timespace(what: string | undefined, on: Pattern, runs: RunRow[]): unknown {
  const stops = on.points.filter((p) => p.typ === 'S').map(({ stpid, stpnm, pdist }) => ({ stpid, stpnm, pdist }))
  const mine = runs.filter((r) => r.pids.includes(on.pid))
  const leftAt = (run: RunRow, pdist: number) => run.first_ping + 240_000 + (pdist / on.ln) * RIDE_S * 1000
  if (what === 'stops') return { rt: mine[0]!.rt, pid: on.pid, version: on.version, versions: 1, rtdir: on.rtdir, ln: on.ln, stops }
  if (what === 'pings') {
    return arrowOf(
      mine.flatMap(({ vid, stst, first_ping }) =>
        Array.from({ length: RIDE_S / STEP_S + 1 }, (_, i) => ({
          vid,
          stst,
          tmstmp: first_ping + 240_000 + i * STEP_S * 1000,
          pdist: Math.round((i * STEP_S * on.ln) / RIDE_S),
          verdict: i === 20 ? 'backward' : 'kept',
          speed_mph: 6.7,
          delay_s: 60,
        })),
      ),
    )
  }
  if (what === 'departures') {
    return arrowOf(
      mine.flatMap((run) =>
        stops.map(({ pdist }, place) => ({
          vid: run.vid,
          stst: run.stst,
          pid: on.pid,
          place,
          departed_at: leftAt(run, pdist),
          scheduled_at: leftAt(run, pdist) - 60_000,
          delay_s: 60,
          bracket_s: 30,
          withdrawn: false,
        })),
      ),
    )
  }
  if (what !== 'timetable') return undefined
  return arrowOf(
    mine.flatMap(({ stst, trip_id }, i) =>
      stops.map(({ pdist }, place) => ({
        pid: on.pid,
        stst,
        kind: i === 3 ? 'missing' : 'run',
        trip_id: trip_id ?? 'mock',
        route_pings: 12,
        place,
        due: Math.round(stst + (pdist / on.ln) * RIDE_S - 60),
        estimated: false,
      })),
    ),
  )
}

/** The answer to `/api/<view>/…`, as JSON or the bytes of an Arrow stream, or undefined for a 404. */
export function distance(view: string, [first, second, third]: (string | undefined)[], rt: string | null, mock: Mock): unknown {
  if (view === 'compare' && first === 'days') {
    return mock.days.toReversed().map((day) => {
      const runs = mock.runs(day)
      const times = runs.flatMap((r) => [r.first_ping, r.last_ping])
      return { day, kind: 'weekday', schedule: 'mock', runs: runs.length, first_ping: Math.min(...times), last_ping: Math.max(...times), holes: [] }
    })
  }
  if (view === 'compare' && first === 'patterns') {
    const runs = mock.days.flatMap((day) => mock.runs(day)).filter((r) => rt === null || r.rt === rt)
    return mock.patterns.flatMap(({ pid, rtdir, ln, points }) => {
      const mine = runs.filter((r) => r.pids.includes(pid))
      const ends = { first_stop: points[0]!.stpnm, last_stop: points.at(-1)!.stpnm }
      return mine.length ? [{ rt: mine[0]!.rt, pid, runs: mine.length, days: mock.days.length, last_day: mock.days[0], rtdir, ln, ...ends }] : []
    })
  }
  if (view !== 'timespace' || !mock.days.includes(first ?? '')) return undefined
  if (second === 'holes') return []
  const on = mock.patterns.find((p) => p.pid === Number(second))
  return on && timespace(third, on, mock.runs(first!))
}
