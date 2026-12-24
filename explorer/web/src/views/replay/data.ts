import { type Table, groups, numbers } from '@/lib/arrow'
import { arrow, json } from '@/lib/api'
import { type PingFacts, type Reading, pingFacts } from '@/lib/ping'
import { fromServiceSeconds } from '@/lib/time'
import type { Verdict } from '@/lib/tokens'
import type { RunId } from '@/lib/types'
import type { Bounds } from '@/map/MapView'
import { FT_PER_DEGREE, LON_SCALE, type Lines, type Track, trackOf } from './motion.ts'

export type Scope = { rt?: string; pid?: number | undefined }

/** Buses all through the day, as the map draws them: `from + i * step` in service seconds. */
export type Timeline = { from: number; to: number; step: number; reporting: number[]; quiet: number[] }

/** A run's kept ping that is farthest from where its pdist puts it, when that is over 1,500 ft. */
export type Far = { vid: string; rt: string; stst: number; s: number; place_error_ft: number; lat: number; lon: number }

export const HOUR_S = 3600

export const replayApi = {
  timeline: (day: string, scope: Scope) => json<Timeline>(`/api/replay/timeline/${day}`, scope),
  far: (day: string, scope: Scope) => json<Far[]>(`/api/replay/far/${day}`, scope),
  lines: (day: string, scope: Scope) => arrow(`/api/replay/lines/${day}`, scope),
  /** The whole city comes an hour at a time, and a chosen route or pattern a day at a time. */
  pings: (day: string, scope: Scope, hour: number) =>
    arrow(
      `/api/replay/pings/${day}`,
      isWholeCity(scope) ? { from_s: hour * HOUR_S, to_s: (hour + 1) * HOUR_S } : scope,
    ),
  runPings: ({ day, vid, stst }: RunId) => arrow(`/api/replay/pings/${day}`, { vid, stst }),
  runLines: ({ day, vid, stst }: RunId) => arrow(`/api/replay/lines/${day}`, { vid, stst }),
}

export const isWholeCity = (scope: Scope) => scope.rt === undefined && scope.pid === undefined

/** A text column as numbers into its distinct values. */
function codes(table: Table, name: string): { code: Int32Array; values: string[] } {
  const column = table.getChild(name)!
  const code = new Int32Array(column.length)
  const values: string[] = []
  const known = new Map<string, number>()
  let row = 0
  for (const chunk of column.data) {
    const words = chunk.dictionary!.toArray() as string[]
    const mine = Array.from(words, (word) => {
      const seen = known.get(word) ?? values.push(word) - 1
      known.set(word, seen)
      return seen
    })
    const raw = chunk.values as Int32Array
    for (let i = 0; i < chunk.length; i++, row++) code[row] = mine[raw[i]!]!
  }
  return { code, values }
}

export type Text = ReturnType<typeof codes>

/** Pings as a track, with what colours and names each one. */
export type Chunk = {
  track: Track
  buses: number
  rows: number
  vid: Text
  rt: Text
  verdict: Text
  pid: Float64Array
  stst: Float64Array
  delay: Float64Array
  speed: Float64Array
}

/** What the card of a run's ping `i` shows. `run` holds that run alone. */
export function factsOf({ track, pid, verdict, speed }: Chunk, i: number, day: string): PingFacts {
  const reading = (j: number): Reading => ({
    at: fromServiceSeconds(day, track.s[j]!),
    pid: pid[j]!,
    pdist: track.pdist[j]!,
    verdict: verdict.values[verdict.code[j]!] as Verdict,
    speed_mph: speed[j]!,
  })
  let last = i - 1
  while (last >= 0 && verdict.values[verdict.code[last]!] !== 'kept') last--
  return pingFacts(reading(i), last < 0 ? undefined : reading(last))
}

export type Stop = { stpid: string; stpnm: string; lon: number; lat: number }

export type LineSet = Lines & {
  /** `rough` is within 40 ft of `path` with a tenth of its points, for drawing every line at once. */
  paths: { line: number; pid: number; path: [number, number][]; rough: [number, number][] }[]
  stops: Stop[]
  bounds: Bounds | undefined
}

const ROUGH_FT = 40

/** Leaves out the points that are within `feet` of the line without them (Douglas and Peucker). */
function simplify(path: [number, number][], feet: number): [number, number][] {
  const keep = new Set([0, path.length - 1])
  const spans: [number, number][] = [[0, path.length - 1]]
  for (let span = spans.pop(); span; span = spans.pop()) {
    const [first, last] = span
    const [x, y] = path[first]!
    const [toX, toY] = path[last]!
    const [alongX, alongY] = [(toX - x) * LON_SCALE, toY - y]
    const long = alongX ** 2 + alongY ** 2
    let farthest = 0
    let at = -1
    for (let i = first + 1; i < last; i++) {
      const [px, py] = [(path[i]![0] - x) * LON_SCALE, path[i]![1] - y]
      const share = long > 0 ? Math.min(1, Math.max(0, (px * alongX + py * alongY) / long)) : 0
      const off = Math.hypot(px - alongX * share, py - alongY * share)
      if (off > farthest) [farthest, at] = [off, i]
    }
    if (farthest * FT_PER_DEGREE <= feet) continue
    keep.add(at)
    spans.push([first, at], [at, last])
  }
  return path.filter((_, i) => keep.has(i))
}

export function readLines(table: Table): LineSet {
  const [line, pid, version] = [numbers(table, 'line'), numbers(table, 'pid'), numbers(table, 'version')]
  const [lon, lat, pdist] = [numbers(table, 'lon'), numbers(table, 'lat'), numbers(table, 'pdist')]
  const [stpid, stpnm] = [table.getChild('stpid')!, table.getChild('stpnm')!]
  const ranges: Lines['ranges'] = new Map()
  const paths: LineSet['paths'] = []
  for (const { start, end } of groups(line)) {
    ranges.set(line[start]!, { start, end, pid: pid[start]!, version: version[start]! })
    const path = Array.from({ length: end - start }, (_, i): [number, number] => [lon[start + i]!, lat[start + i]!])
    paths.push({ line: line[start]!, pid: pid[start]!, path, rough: simplify(path, ROUGH_FT) })
  }
  const stops = new Map<string, Stop>()
  let [west, south, east, north] = [Infinity, Infinity, -Infinity, -Infinity]
  for (let i = 0; i < line.length; i++) {
    west = Math.min(west, lon[i]!)
    east = Math.max(east, lon[i]!)
    south = Math.min(south, lat[i]!)
    north = Math.max(north, lat[i]!)
    const id: string | null = stpid.get(i)
    if (id && !stops.has(id)) stops.set(id, { stpid: id, stpnm: String(stpnm.get(i)), lon: lon[i]!, lat: lat[i]! })
  }
  return { ranges, lon, lat, pdist, paths, stops: [...stops.values()], bounds: west <= east ? [west, south, east, north] : undefined }
}

const degrees = (column: Float64Array) => column.map((v) => v / 1e6)

export function readPings(table: Table, lines: Lines): Chunk {
  const vid = codes(table, 'vid')
  const runs = groups(vid.code)
  const starts = Int32Array.from([...runs.map((r) => r.start), table.numRows])
  const track = trackOf(
    {
      starts,
      s: numbers(table, 's'),
      lon: degrees(numbers(table, 'lon_e6')),
      lat: degrees(numbers(table, 'lat_e6')),
      hdg: numbers(table, 'hdg'),
      pdist: numbers(table, 'pdist'),
      line: numbers(table, 'line'),
      placeError: numbers(table, 'place_error_ft'),
      shown: numbers(table, 'shown_s'),
    },
    lines,
  )
  return {
    track,
    buses: runs.length,
    rows: table.numRows,
    vid,
    rt: codes(table, 'rt'),
    verdict: codes(table, 'verdict'),
    pid: numbers(table, 'pid'),
    stst: numbers(table, 'stst'),
    delay: numbers(table, 'delay_s'),
    speed: numbers(table, 'speed_mph'),
  }
}

const read = new WeakMap<Table, { lines: Lines; chunk: Chunk }>()

/** `readPings`, once for each answer and set of lines. */
export function chunkOf(table: Table, lines: Lines): Chunk {
  const known = read.get(table)
  if (known?.lines === lines) return known.chunk
  const chunk = readPings(table, lines)
  read.set(table, { lines, chunk })
  return chunk
}

const readLineSets = new WeakMap<Table, LineSet>()

export function lineSetOf(table: Table): LineSet {
  const known = readLineSets.get(table)
  if (known) return known
  const lines = readLines(table)
  readLineSets.set(table, lines)
  return lines
}
