/** The made-up answers of `/api/replay` and `/api/live`, from the mock's patterns and runs. */
import { tableFromArrays, tableToIPC } from 'apache-arrow'
import type { Pattern, RunRow } from '../src/lib/types.ts'

type World = { pattern: (pid: number) => Pattern | undefined; runs: (day: string) => RunRow[] }

const PING_S = 30
const HOUR = 3600
const LIVE_DAY = '2026-01-07'

const midnightOf = (day: string) => Date.parse(`${day}T06:00:00Z`)
const seconds = (day: string, at: number) => (at - midnightOf(day)) / 1000

/** Where a run is at a second of the day: at its first stop until `stst`, then along at an even speed. */
function placeOf({ pattern }: World, run: RunRow, day: string, s: number) {
  const { points, ln, version } = pattern(run.pids[0]!)!
  const pdist = Math.max(0, Math.min(1, (s - run.stst) / (seconds(day, run.last_ping) - run.stst))) * ln
  const after = Math.max(1, points.findIndex((p) => p.pdist >= pdist))
  const [a, b] = [points[after - 1]!, points[after]!]
  const share = (pdist - a.pdist) / (b.pdist - a.pdist)
  return { pdist: Math.round(pdist), lat: a.lat + (b.lat - a.lat) * share, lon: a.lon + (b.lon - a.lon) * share, version, hdg: b.lon > a.lon ? 90 : 270 }
}

function wantedRuns(world: World, day: string, query: URLSearchParams): RunRow[] {
  const rts = query.get('rt')?.split(',')
  return world
    .runs(day)
    .filter(
      (run) =>
        (!rts || rts.includes(run.rt)) &&
        (!query.has('pid') || run.pids[0] === Number(query.get('pid'))) &&
        (!query.has('vid') || (run.vid === query.get('vid') && run.stst === Number(query.get('stst')))),
    )
    .toSorted((a, b) => a.vid.localeCompare(b.vid) || a.stst - b.stst)
}

function pings(world: World, day: string, query: URLSearchParams) {
  const [from, to] = [Number(query.get('from_s') ?? 0), Number(query.get('to_s') ?? 40 * HOUR)]
  const rows = wantedRuns(world, day, query).flatMap((run) => {
    const [first, last] = [seconds(day, run.first_ping), seconds(day, run.last_ping)]
    return Array.from({ length: Math.floor((last - first) / PING_S) + 1 }, (_, i) => {
      const s = first + i * PING_S
      const { pdist, lat, lon, hdg } = placeOf(world, run, day, s)
      return {
        vid: run.vid,
        rt: run.rt,
        verdict: s < run.stst ? 'before_start' : 'kept',
        line: run.pids[0]!,
        pid: run.pids[0]!,
        delay_s: run.median_delay_s ?? 0,
        stst: run.stst,
        s,
        lat_e6: Math.round(lat * 1e6),
        lon_e6: Math.round(lon * 1e6),
        hdg,
        pdist,
        speed_mph: 7,
        place_error_ft: 0,
        shown_s: s + PING_S <= last ? PING_S : 120,
      }
    }).filter((ping) => ping.s >= from - 900 && ping.s <= to + 120)
  })
  const names = ['vid', 'rt', 'verdict', 'line', 'pid', 'delay_s', 'stst', 's', 'lat_e6', 'lon_e6', 'hdg', 'pdist', 'speed_mph', 'place_error_ft', 'shown_s'] as const
  return tableFromArrays(Object.fromEntries(names.map((name) => [name, rows.map((row) => row[name])])))
}

function lines(world: World, day: string, query: URLSearchParams) {
  const pids = [...new Set(wantedRuns(world, day, query).map((run) => run.pids[0]!))].toSorted((a, b) => a - b)
  const rows = pids.flatMap((pid) => {
    const { points, version } = world.pattern(pid)!
    return points.map((p) => ({ line: pid, pid, version, lat: p.lat, lon: p.lon, pdist: p.pdist, stpid: p.stpid, stpnm: p.stpnm }))
  })
  const names = ['line', 'pid', 'version', 'lat', 'lon', 'pdist', 'stpid', 'stpnm'] as const
  return tableFromArrays(Object.fromEntries(names.map((name) => [name, rows.map((row) => row[name])])))
}

function timeline(world: World, day: string, query: URLSearchParams) {
  const runs = wantedRuns(world, day, query)
  const all = world.runs(day)
  const from = Math.min(...all.map((run) => seconds(day, run.first_ping)))
  const to = Math.max(...all.map((run) => seconds(day, run.last_ping)))
  const at = Array.from({ length: Math.floor((to - from) / 60) + 1 }, (_, i) => from + i * 60)
  const reporting = at.map((s) => runs.filter((run) => seconds(day, run.first_ping) <= s && s < seconds(day, run.last_ping) + 120).length)
  return { from, to: at.at(-1)!, step: 60, reporting, quiet: at.map(() => 0) }
}

/** The made-up day's 08:00 as if it were now. */
function live(world: World) {
  const now = Date.now()
  const s = 8 * HOUR
  const buses = world
    .runs(LIVE_DAY)
    .filter((run) => seconds(LIVE_DAY, run.first_ping) <= s && s <= seconds(LIVE_DAY, run.last_ping))
    .map((run) => {
      const trail = Array.from({ length: 20 }, (_, i) => {
        const back = (19 - i) * PING_S
        const { lon, lat, pdist } = placeOf(world, run, LIVE_DAY, s - back)
        return [lon, lat, now - 15_000 - back * 1000, pdist, run.pids[0]!]
      })
      const { lon, lat, pdist, hdg } = placeOf(world, run, LIVE_DAY, s)
      const last = { lat, lon, hdg, pid: run.pids[0]!, rt: run.rt, des: run.des, pdist, dly: false, stsd: LIVE_DAY, stst: run.stst }
      return { vid: run.vid, tmstmp: now - 15_000, inserted_at: now - 3000, ...last, trail }
    })
  return { now, read_at: now, error: null, picture: { newest_ping: now - 15_000, newest_stored: now - 3000, buses } }
}

/** The answer for a path below `/api`: Arrow as bytes, anything else as JSON. */
export function answerMap(world: World, [view, what, day]: string[], query: URLSearchParams): unknown {
  if (view === 'live' && what === 'buses') return live(world)
  if (view !== 'replay' || !day) return undefined
  if (what === 'timeline') return timeline(world, day, query)
  if (what === 'far') return []
  if (what === 'pings') return tableToIPC(pings(world, day, query), 'stream')
  if (what === 'lines') return tableToIPC(lines(world, day, query), 'stream')
  return undefined
}
