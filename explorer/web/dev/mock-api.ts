/**
 * A stand-in for the shared endpoints of explorer/DESIGN.md, so the web app runs before there is a
 * database. Everything it says is made up: routes F1 to F4 don't exist, and nor do their stops.
 *
 *   node dev/mock-api.ts [port]
 */
import { randomUUID } from 'node:crypto'
import { type IncomingMessage, type Server, createServer } from 'node:http'
import type { AddressInfo } from 'node:net'
import { answerMap } from './mock-map.ts'
import type { Day, DayRoute, Flag, Pattern, PatternDetails, RunDetails, RunRow, StopDetails } from '../src/lib/types.ts'
import type { NearAnswer, RunAnswer } from '../src/views/run/model.ts'
import { distance } from './mock-distance.ts'

const DAYS = ['2026-01-07', '2026-01-06', '2026-01-05']
const ROUTES = ['F1', 'F2', 'F3', 'F4']
const STOPS = 24
const LENGTH = 26_400
const VERSION = Date.parse('2026-01-01T00:00:00Z')

const pidsOf = (rt: string) => {
  const n = ROUTES.indexOf(rt) + 1
  return [9000 + n * 10 + 1, 9000 + n * 10 + 2]
}
const routeOf = (pid: number) => ROUTES[Math.floor((pid - 9000) / 10) - 1]

function pattern(pid: number): Pattern | undefined {
  const rt = routeOf(pid)
  if (!rt || !pidsOf(rt).includes(pid)) return undefined
  const n = ROUTES.indexOf(rt)
  const eastbound = pid % 10 === 1
  const points = Array.from({ length: STOPS * 2 - 1 }, (_, i) => {
    const share = i / (STOPS * 2 - 2)
    const along = eastbound ? share : 1 - share
    const isStop = i % 2 === 0
    return {
      seq: i + 1,
      typ: isStop ? ('S' as const) : ('W' as const),
      stpid: isStop ? `mock-${pid}-${i / 2 + 1}` : null,
      stpnm: isStop ? `Mock stop ${rt}-${i / 2 + 1}` : null,
      lat: 41.87 + n * 0.018 + (eastbound ? 0 : 0.0003) + Math.sin(along * 5 + n) * 0.002,
      lon: -87.74 + along * 0.1,
      pdist: Math.round(share * LENGTH),
    }
  })
  return { pid, version: VERSION, versions: [VERSION], rtdir: eastbound ? 'Eastbound' : 'Westbound', ln: LENGTH, points }
}

function runs(day: string): RunRow[] {
  const midnight = Date.parse(`${day}T06:00:00Z`)
  return ROUTES.flatMap((rt, r) =>
    Array.from({ length: 40 }, (_, i) => {
      const stst = 18_000 + i * 1800
      const seed = (r * 41 + i * 17 + DAYS.indexOf(day) * 5) % 23
      const pings = 70 + seed
      const long = seed > 19
      return {
        rt,
        vid: String(9100 + r * 40 + (i % 12)),
        stst,
        rts: [rt],
        pids: [pidsOf(rt)[i % 2]!],
        des: i % 2 === 0 ? 'Mock East Terminal' : 'Mock West Terminal',
        tablockid: `${rt} -${800 + (i % 12)}`,
        trip_id: seed === 5 ? null : `mock-${rt}-${i}`,
        feed_id: 'mock',
        first_ping: midnight + (stst - 240) * 1000,
        last_ping: midnight + (stst + 2700) * 1000,
        pings,
        no_pattern: 0,
        off_start: seed % 3,
        stale: long ? 4 : 0,
        before_start: seed % 5,
        backward: seed % 4 === 0 ? 1 : 0,
        too_fast: 0,
        stops_expected: STOPS,
        stops_labelled: long ? STOPS - 3 : STOPS,
        withdrawn: 0,
        max_bracket_s: long ? 760 : 31 + seed,
        max_gap_s: long ? 730 : 60,
        max_place_error_ft: 80 + seed * 12,
        median_delay_s: (seed - 6) * 25,
      }
    }),
  )
}

const details = {
  run(day: string, vid: string, stst: number): RunDetails | undefined {
    const row = DAYS.includes(day) ? runs(day).find((r) => r.vid === vid && r.stst === stst) : undefined
    const on = row && pattern(row.pids[0]!)
    const stops = on?.points.filter((p) => p.typ === 'S')
    return row && { ...row, day, rtdir: on?.rtdir ?? null, first_stop: stops?.[0]?.stpnm ?? null, last_stop: stops?.at(-1)?.stpnm ?? null }
  },
  stop(stpid: string, day: string | null): StopDetails | undefined {
    const pid = Number(stpid.split('-')[1])
    const stop = pattern(pid)?.points.find((p) => p.stpid === stpid)
    return (
      stop && {
        stpid,
        stpnm: stop.stpnm!,
        lat: stop.lat,
        lon: stop.lon,
        patterns: [pid],
        routes: [routeOf(pid)!],
        day,
        labels: day === null ? null : 20,
        median_delay_s: day === null ? null : 95,
        long_bracket_share: day === null ? null : 0.031,
      }
    )
  },
  pattern(pid: number, day: string | null): PatternDetails | undefined {
    const found = pattern(pid)
    return (
      found && {
        pid,
        version: VERSION,
        rt: routeOf(pid)!,
        routes: [routeOf(pid)!],
        rtdir: found.rtdir,
        stops: STOPS,
        first_stop: found.points[0]!.stpnm,
        last_stop: found.points.at(-1)!.stpnm,
        ln: found.ln,
        day,
        runs: day === null ? null : 20,
        median_run_time_s: day === null ? null : 2580,
        coverage: day === null ? null : 0.962,
      }
    )
  },
}

/** A made-up cell of the Health view, with one bad hour on the last day. */
function figure(row: number, column: number) {
  const value = row === 0 && column === 10 ? 0.4 : ((row * 7 + column * 3) % 11) / 200
  return { bad: Math.round(value * 1000), of: 1000, value, runs: column < 2 ? 2 : 40 }
}

/** The Health view's answers, the same for every measure. */
function health(kind: string | undefined, query: URLSearchParams): unknown {
  const day = query.get('day') ?? DAYS[0]!
  if (kind === 'overview') {
    const measures = ['no_label', 'bracket_600', 'no_trip', 'missing', 'missing_heard', 'missing_silent', 'missing_maybe', 'pings']
    return {
      days: DAYS.toReversed().map((d) => ({ day: d, kind: 'weekday', exported: true })),
      figures: measures.flatMap((measure, m) => DAYS.map((d, i) => ({ measure, day: d, ...figure(i, m + 2) }))),
    }
  }
  if (kind === 'grid') {
    const byDay = query.get('by') === 'route-day'
    const rows = query.get('by') === 'day-hour' ? DAYS : ROUTES
    const columns = byDay ? DAYS.toReversed() : Array.from({ length: 20 }, (_, i) => String(i + 5))
    const cells = rows.flatMap((row, r) => [...columns, null].map((column, c) => ({ row, column, trips: 40, ...figure(r, c) })))
    return { measure: query.get('measure'), by: query.get('by'), rows, columns, cells }
  }
  if (kind === 'runs') {
    const rows = runs(day).filter((r) => r.stops_expected! > r.stops_labelled)
    return {
      measure: query.get('measure'),
      total: rows.length,
      rows: rows.map((r) => ({ rt: r.rt, vid: r.vid, stst: r.stst, bad: 3, of: STOPS, worst: r.max_bracket_s, at: r.first_ping })),
    }
  }
  if (kind !== 'shape') return undefined
  const end = { rt: 'F1', vid: '9100', stst: 18_000 }
  return {
    name: query.get('name'),
    edges: [0.05, 0.2, 0.5],
    bins: [120, 30, 9, 1].map((count) => ({ count, usual: count * 1.2 })),
    count: 160,
    without: 4,
    others: 2,
    least: { ...end, value: 0 },
    most: { ...end, value: 0.9 },
  }
}

const feetAt = (i: number) => (i === 30 ? 9000 : Math.min(LENGTH, i * 400))

/** The Run view's own endpoint: a bus on time but for one ping that went back. */
function laidOut(day: string, vid: string, stst: number): RunAnswer | undefined {
  const row = DAYS.includes(day) ? runs(day).find((r) => r.vid === vid && r.stst === stst) : undefined
  const on = row && pattern(row.pids[0]!)
  if (!row || !on) return undefined
  const start = row.first_ping
  const pings = Array.from({ length: 67 }, (_, i): RunAnswer['pings'][number] => {
    const { lat, lon } = on.points.findLast((p) => p.pdist <= feetAt(i))!
    return {
      tmstmp: start + i * 30_000,
      pid: on.pid,
      lat,
      lon,
      pdist: feetAt(i),
      verdict: i === 30 ? 'backward' : 'kept',
      speed_mph: i === 0 || i === 30 ? null : 9.1,
      gap_s: i === 0 ? null : 30,
      place_error_ft: 20,
      stretch: 0,
      along: feetAt(i),
      why: i === 30 ? 'It went back 2,600 ft from the last kept ping.' : 'It is 400 ft on from the last kept ping, 30 s before.',
      against: i === 0 ? null : start + (i - 1) * 30_000,
    }
  })
  const stops = on.points
    .filter((p) => p.typ === 'S')
    .map((p): RunAnswer['stops'][number] => {
      const before = Math.floor(p.pdist / 400)
      const left = p.pdist < LENGTH ? Math.round(start + (p.pdist / 400) * 30_000) : null
      return {
        stpid: p.stpid!, stpnm: p.stpnm!, visit: 1, seq: p.seq, pid: on.pid, stretch: 0, lat: p.lat, lon: p.lon,
        along: p.pdist, expected: true, arrived_at: left, departed_at: left, bracket_s: left && 30,
        pattern_gap_s: 3600, pattern_backfilled: false, known_at: left, withdrawn: false,
        scheduled_at: left && left - 60_000, delay_s: left && 60,
        from_ping: left && start + before * 30_000, to_ping: left && start + (before + 1) * 30_000,
      }
    })
  const stretch = { pid: on.pid, version: on.version, track: 0, since: start, offset: 0, rtdir: on.rtdir, ln: on.ln, points: on.points }
  return { day, run: row, stretches: [stretch], pings, stops }
}

function near(day: string, vid: string, stst: number): NearAnswer {
  return {
    bus: runs(day).filter((r) => r.vid === vid),
    trip: DAYS.flatMap((d) => runs(d).filter((r) => r.vid === vid && r.stst === stst).map((r) => ({ ...r, day: d }))),
  }
}

const flags: Flag[] = []

async function bodyOf(request: IncomingMessage): Promise<Omit<Flag, 'id' | 'created_at'>> {
  let text = ''
  for await (const chunk of request) text += String(chunk)
  return JSON.parse(text)
}

/** The answer for a request, or undefined for a 404. */
async function answer(request: IncomingMessage): Promise<unknown> {
  const url = new URL(request.url ?? '/', 'http://mock')
  const [, api, first, second, third, ...rest] = url.pathname.split('/').map(decodeURIComponent)
  if (api !== 'api') return undefined
  if (first === 'flags') {
    if (request.method === 'POST') {
      const flag = { id: randomUUID(), created_at: Date.now(), ...(await bodyOf(request)) }
      flags.push(flag)
      return flag
    }
    if (request.method === 'DELETE') {
      const at = flags.findIndex((f) => f.id === second)
      return at < 0 ? undefined : flags.splice(at, 1)[0]
    }
    return flags
  }
  if (first === 'days' && !second) {
    return DAYS.map((day, i): Day => ({
      day,
      runs: ROUTES.length * 40,
      pings: 12_800,
      labels: 3800,
      routes: ROUTES.length,
      checks_ok: i !== 2,
      exported_at: Date.parse(`${day}T18:00:00Z`) + 86_400_000,
    }))
  }
  if (first === 'days' && DAYS.includes(second ?? '')) {
    if (third === 'routes') return ROUTES.map((rt): DayRoute => ({ rt, runs: 40, pids: pidsOf(rt) }))
    if (third === 'runs') {
      const query = url.searchParams
      return runs(second!).filter(
        (r) =>
          (!query.has('rt') || r.rt === query.get('rt')) &&
          (!query.has('vid') || r.vid === query.get('vid')) &&
          (!query.has('pid') || r.pids.includes(Number(query.get('pid')))),
      )
    }
  }
  if (first === 'health') return health(second, url.searchParams)
  if (first === 'run' && second && third) {
    return rest[1] === 'near' ? near(second, third, Number(rest[0])) : laidOut(second, third, Number(rest[0]))
  }
  if (first === 'timespace' || first === 'compare') {
    const patterns = ROUTES.flatMap(pidsOf).map((pid) => pattern(pid)!)
    return distance(first, [second, third, ...rest], url.searchParams.get('rt'), { days: DAYS, patterns, runs })
  }
  if (first === 'patterns') return pattern(Number(second))
  if (first === 'details' && second === 'run') return details.run(third ?? '', rest[0] ?? '', Number(rest[1]))
  if (first === 'details' && second === 'stop') return details.stop(third ?? '', url.searchParams.get('day'))
  if (first === 'details' && second === 'pattern') return details.pattern(Number(third), url.searchParams.get('day'))
  return answerMap({ pattern, runs }, [first ?? '', second ?? '', third ?? ''], url.searchParams)
}

/** Serve the made-up API. Port 0 picks a free one. */
export function startMock(port = 0): Promise<{ url: string; server: Server }> {
  const server = createServer(async (request, response) => {
    const body = await answer(request)
    if (body instanceof Uint8Array) {
      response.writeHead(200, { 'content-type': 'application/vnd.apache.arrow.stream' })
      response.end(body)
      return
    }
    response.writeHead(body === undefined ? 404 : 200, { 'content-type': 'application/json' })
    response.end(body instanceof Uint8Array ? body : JSON.stringify(body ?? { detail: 'The mock has no such thing' }))
  })
  return new Promise((resolve) => {
    server.listen(port, '127.0.0.1', () => {
      resolve({ url: `http://127.0.0.1:${(server.address() as AddressInfo).port}`, server })
    })
  })
}

if (import.meta.main) {
  const { url } = await startMock(Number(process.argv[2] ?? 8000))
  console.log(`Made-up API at ${url}`)
}
