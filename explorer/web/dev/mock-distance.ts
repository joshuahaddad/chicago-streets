/** Made-up answers for the Time-space and Compare views. */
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

function grouped<K, T>(items: T[], key: (item: T) => K): Map<K, T[]> {
  const out = new Map<K, T[]>()
  for (const item of items) out.set(key(item), [...(out.get(key(item)) ?? []), item])
  return out
}

type On = { day: string; run: RunRow; on: Pattern }

/** One pattern in Compare, on every day. Every run rides it at one speed, later days a little slower. */
function comparePattern(what: string | undefined, on: Pattern, ran: On[], days: string[], stst: number): unknown {
  const stops = on.points.filter((p) => p.typ === 'S').map(({ stpid, stpnm, pdist }) => ({ stpid, stpnm, pdist }))
  const last = stops.length - 1
  const cuts = [0, Math.floor(last / 2), last]
  const rode = (day: string, feet: number) => (feet / on.ln) * (RIDE_S + days.indexOf(day) * 60)
  const leg = ({ day, run }: On, i: number, from: number, to: number) => ({
    day,
    vid: run.vid,
    stst: run.stst,
    leg: i,
    left: run.first_ping + rode(day, stops[from]!.pdist) * 1000,
    took_s: rode(day, stops[to]!.pdist - stops[from]!.pdist),
    scheduled_s: ((stops[to]!.pdist - stops[from]!.pdist) / on.ln) * RIDE_S,
  })
  if (what === 'road') {
    const patterns = [{ pid: on.pid, timed: ran.length, runs: ran.length, first_day: days.at(-1), last_day: days[0] }]
    const ends = { from_place: 0, to_place: last, cuts }
    return { rt: ran[0]!.run.rt, pid: on.pid, rtdir: on.rtdir, ln: on.ln, ...ends, stops, patterns, runs: ran.length }
  }
  if (what === 'runs') return arrowOf(ran.map((r) => leg(r, 0, 0, last)))
  if (what === 'legs') return arrowOf(ran.flatMap((r) => [leg(r, 0, 0, cuts[1]!), leg(r, 1, cuts[1]!, last)]))
  if (what === 'trips') {
    return [...grouped(ran, (r) => r.run.stst)].map(([start, runs]) => {
      const which = [...new Set(runs.map((r) => r.day))].toSorted()
      return { stst: start, runs: runs.length, days: which.length, which, median_s: RIDE_S, spread_s: 120 }
    })
  }
  const mine = ran.filter((r) => r.run.stst === stst)
  if (mine.length === 0) return undefined
  return arrowOf(
    mine.flatMap(({ day, run }) =>
      stops.map(({ pdist }, place) => {
        const at = run.first_ping + rode(day, pdist) * 1000
        return { day, vid: run.vid, stst, place, arrived_at: at, departed_at: at, due_s: Math.round((pdist / on.ln) * RIDE_S), bracket_s: 30 }
      }),
    ),
  )
}

function compare([what, id, part]: (string | undefined)[], mock: Mock): unknown {
  const all = mock.days.flatMap((day) =>
    mock.runs(day).flatMap((run) => {
      const on = mock.patterns.find((p) => run.pids.includes(p.pid))
      return on ? [{ day, run, on }] : []
    }),
  )
  if (what === 'pattern' || what === 'trips' || what === 'trip') {
    const on = mock.patterns.find((p) => p.pid === Number(id))
    const ran = all.filter((r) => r.on === on)
    return on && ran.length ? comparePattern(what === 'pattern' ? (part ?? 'road') : what, on, ran, mock.days, Number(part)) : undefined
  }
  if (what === 'stop') {
    const ran = all.filter((r) => r.on.points.some((p) => p.stpid === id))
    const stop = ran[0]?.on.points.find((p) => p.stpid === id)
    if (!stop) return undefined
    const { rt } = ran[0]!.run
    if (part !== 'departures') return { stpid: id, stpnm: stop.stpnm, routes: [{ rt, departures: ran.length }], rt }
    const leftAt = (run: RunRow, on: Pattern) => run.first_ping + (stop.pdist / on.ln) * RIDE_S * 1000
    const rows = ran.map(({ day, run, on }) => ({ day, vid: run.vid, stst: run.stst, left: leftAt(run, on), delay_s: 60 }))
    return arrowOf(rows.toSorted((a, b) => a.day.localeCompare(b.day) || a.left - b.left))
  }
  const byBus = grouped(all, (r) => r.run.vid)
  if (what === 'buses') {
    return [...byBus].map(([vid, ran]) => ({ vid, days: mock.days.length, runs: ran.length, routes: 1, overlaps: 0, longest_overlap_s: null }))
  }
  const ran = what === 'bus' ? byBus.get(id ?? '') : undefined
  return ran && { vid: id, silences: [], jumps: [], runs: ran.map(({ day, run }) => ({ ...run, day })).toSorted((a, b) => a.first_ping - b.first_ping) }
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
  if (view === 'compare') return compare([first, second, third], mock)
  if (view !== 'timespace' || !mock.days.includes(first ?? '')) return undefined
  if (second === 'holes') return []
  const on = mock.patterns.find((p) => p.pid === Number(second))
  return on && timespace(third, on, mock.runs(first!))
}
