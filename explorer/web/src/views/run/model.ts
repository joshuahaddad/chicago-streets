import type { Bounds } from '@/map/MapView'
import { MPH, type PingFacts, pingFacts } from '../../lib/ping.ts'
import { toServiceSeconds } from '../../lib/time.ts'
import type { Verdict } from '@/lib/tokens'
import type { PatternPoint, RunRow } from '@/lib/types'

/** `GET /api/run/{day}/{vid}/{stst}`: src/chicago_streets_explorer/views/run.py. `along` is feet along the whole run. */
export type Ping = {
  tmstmp: number
  pid: number
  lat: number
  lon: number
  pdist: number
  verdict: Verdict
  speed_mph: number | null
  gap_s: number | null
  place_error_ft: number | null
  stretch: number
  along: number
  against: number | null
  leg?: Leg | undefined
}

/** How fast the bus went from the ping before, kept or not, straight between their GPS positions. */
export type Leg = { seconds: number; mph: number }

export type Stop = {
  stpid: string
  stpnm: string
  visit: number
  seq: number
  pid: number
  stretch: number | null
  lat: number | null
  lon: number | null
  along: number | null
  expected: boolean
  arrived_at: number | null
  departed_at: number | null
  bracket_s: number | null
  pattern_gap_s: number | null
  pattern_backfilled: boolean | null
  known_at: number | null
  withdrawn: boolean | null
  scheduled_at: number | null
  delay_s: number | null
  from_ping: number | null
  to_ping: number | null
}

export type Stretch = {
  pid: number
  version: number | null
  track: number | null
  since: number
  offset: number
  rtdir: string | null
  ln: number | null
  points: PatternPoint[]
}

export type RunAnswer = { day: string; run: RunRow; stretches: Stretch[]; pings: Ping[]; stops: Stop[] }

export type NearRun = Pick<RunRow, 'rt' | 'vid' | 'stst' | 'des' | 'stops_expected' | 'stops_labelled' | 'median_delay_s'>
export type NearAnswer = { bus: NearRun[]; trip: (NearRun & { day: string })[] }

/** A run with its times in seconds of the service day. */
export type Model = RunAnswer & {
  sec: (epochMs: number) => number
  kept: Ping[]
  silences: { from: number; to: number }[]
  x: [number, number]
  y: [number, number]
}

/** No ping for this long is a silence, and a bracket this long is a weak label. */
export const LONG_S = 120
/** A ping this far from where its `pdist` lies is joined to that place by a line. */
export const FAR_OFF_FT = 500

export const stopKey = (stop: { stpid: string; visit: number }) => `${stop.stpid}.${stop.visit}`

export const isLabelled = (stop: Stop) => stop.departed_at !== null && !stop.withdrawn

const FEET_A_DEGREE = 364_567

const feetBetween = (a: Ping, b: Ping) =>
  Math.hypot(b.lat - a.lat, (b.lon - a.lon) * Math.cos((a.lat * Math.PI) / 180)) * FEET_A_DEGREE

/** Every ping with its leg. `pdist` can freeze or lag, so this reads only the position. */
export function withLegs(pings: Ping[]): Ping[] {
  return pings.map((ping, i) => {
    const before = pings[i - 1]
    if (!before) return ping
    const seconds = (ping.tmstmp - before.tmstmp) / 1000
    return { ...ping, leg: { seconds, mph: (feetBetween(before, ping) / seconds) * MPH } }
  })
}

/** What a ping's card shows. */
export function factsOf({ kept }: Model, ping: Ping): PingFacts {
  const last = kept.findLast((p) => p.tmstmp < ping.tmstmp)
  return pingFacts({ ...ping, at: ping.tmstmp }, last && { ...last, at: last.tmstmp })
}

export function modelOf(answer: RunAnswer): Model {
  const { day, stops, stretches } = answer
  const pings = withLegs(answer.pings)
  const sec = (epochMs: number) => toServiceSeconds(day, epochMs)
  const times = [
    ...pings.map((p) => p.tmstmp),
    ...stops.flatMap((s) => [s.scheduled_at, s.departed_at, s.arrived_at]),
  ].flatMap((t) => (t === null ? [] : [sec(t)]))
  const start = Math.min(...times)
  const end = Math.max(...times)
  const edge = Math.max(60, (end - start) * 0.015)
  const alongs = [...pings.map((p) => p.along), ...stretches.map((s) => s.offset + (s.ln ?? 0)), 1000]
  const top = Math.max(...alongs)
  return {
    ...answer,
    pings,
    sec,
    kept: pings.filter((p) => p.verdict === 'kept'),
    silences: pings.flatMap((p, i) =>
      i > 0 && p.tmstmp - pings[i - 1]!.tmstmp >= LONG_S * 1000 ? [{ from: sec(pings[i - 1]!.tmstmp), to: sec(p.tmstmp) }] : [],
    ),
    x: [start - edge, end + edge],
    y: [Math.min(0, ...alongs) - top * 0.015, top * 1.015],
  }
}

/** Where `pdist` feet is on a pattern's line. */
export function placeOn(points: PatternPoint[], pdist: number): { lat: number; lon: number } | undefined {
  const next = points.findIndex((point) => point.pdist >= pdist)
  if (points.length === 0) return undefined
  if (next === 0) return points[0]
  if (next < 0) return points.at(-1)
  const [a, b] = [points[next - 1]!, points[next]!]
  const share = b.pdist === a.pdist ? 0 : (pdist - a.pdist) / (b.pdist - a.pdist)
  return { lat: a.lat + share * (b.lat - a.lat), lon: a.lon + share * (b.lon - a.lon) }
}

/** Where the labels take the bus to be at a moment: between its two kept pings, at a steady speed along the pattern. */
export function busAt({ kept, stretches, sec }: Model, t: number): { lat: number; lon: number } | undefined {
  const next = kept.findIndex((p) => sec(p.tmstmp) >= t)
  if (next < 0) return undefined
  const b = kept[next]!
  const a = kept[next - 1]
  if (!a) return sec(b.tmstmp) === t ? { lat: b.lat, lon: b.lon } : undefined
  const share = (t - sec(a.tmstmp)) / (sec(b.tmstmp) - sec(a.tmstmp))
  if (a.stretch === b.stretch) {
    return placeOn(stretches[a.stretch]!.points, a.pdist + share * (b.pdist - a.pdist))
  }
  return { lat: a.lat + share * (b.lat - a.lat), lon: a.lon + share * (b.lon - a.lon) }
}

/** The ping sent nearest to a moment, kept or not, if there is one within a minute. */
export function pingNear({ pings, sec }: Model, t: number): Ping | undefined {
  let best: Ping | undefined
  let nearest = 60
  for (const ping of pings) {
    const apart = Math.abs(sec(ping.tmstmp) - t)
    if (apart <= nearest) [best, nearest] = [ping, apart]
  }
  return best
}

/** Pings in a row that weren't kept, with one verdict. */
export type DroppedGroup = { verdict: Verdict; pings: Ping[] }

export function droppedGroups(pings: Ping[]): DroppedGroup[] {
  const groups: DroppedGroup[] = []
  let last: Verdict | undefined
  for (const ping of pings) {
    if (ping.verdict !== 'kept') {
      if (ping.verdict === last) groups.at(-1)!.pings.push(ping)
      else groups.push({ verdict: ping.verdict, pings: [ping] })
    }
    last = ping.verdict
  }
  return groups
}

export function boundsOfRun({ pings, stretches }: RunAnswer): Bounds | undefined {
  const places = [...pings, ...stretches.flatMap((s) => s.points)]
  if (places.length === 0) return undefined
  const lons = places.map((p) => p.lon)
  const lats = places.map((p) => p.lat)
  return [Math.min(...lons), Math.min(...lats), Math.max(...lons), Math.max(...lats)]
}
