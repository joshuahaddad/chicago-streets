/** The time-space view's arithmetic: runs as lines, the waits between buses at a stop, and speed along the road. */
import { type Table, groups, numbers, strings } from '../../lib/arrow.ts'
import { toServiceSeconds } from '../../lib/time.ts'
import type { Verdict } from '../../lib/tokens.ts'

export type Stop = { stpid: string; stpnm: string; pdist: number }

export type PatternInfo = {
  rt: string
  pid: number
  version: number
  versions: number
  rtdir: string
  ln: number
  stops: Stop[]
}

/** When the whole city's pings stopped, or arrived with no stored pattern to judge them by. */
export type Hole = { kind: 'silent' | 'unjudged'; from: number; to: number }

/** Longer than this between two kept pings and the line is broken: two pings or more are missing. */
export const SILENCE_S = 120
export const BUNCHED_S = 60
export const LONG_GAP_S = 900
/** A wait the timetable itself has at night is not a wait for a bus. */
export const BREAK_S = 7200

/** One run's path. NaN breaks it. `silences` are the stretches between its pieces: [t0, feet0, t1, feet1]. */
export type Line = {
  id: string
  t: number[]
  feet: number[]
  speed: number[]
  delay: number[]
  silences: [number, number, number, number][]
}

export type Dropped = { id: string; t: number; feet: number; verdict: Verdict }
export type Pings = { lines: Line[]; dropped: Dropped[]; jumps: [number, number, number, number][] }

export const runKey = (vid: string | null, stst: number) => `${vid}/${stst}`

function push(line: Line, t: number, feet: number, speed: number, delay: number, broken: boolean) {
  const lastT = line.t.at(-1)
  if (lastT !== undefined && broken) {
    line.silences.push([lastT, line.feet.at(-1)!, t, feet])
    line.t.push(Number.NaN)
    line.feet.push(Number.NaN)
    line.speed.push(Number.NaN)
    line.delay.push(Number.NaN)
  }
  line.t.push(t)
  line.feet.push(feet)
  line.speed.push(speed)
  line.delay.push(delay)
}

const emptyLine = (id: string): Line => ({ id, t: [], feet: [], speed: [], delay: [], silences: [] })

/** The kept pings as lines broken at silences, and the ones set aside, each joined to the ping before it. */
export function readPings(table: Table, day: string): Pings {
  const vid = strings(table, 'vid')
  const stst = numbers(table, 'stst')
  const at = numbers(table, 'tmstmp')
  const pdist = numbers(table, 'pdist')
  const speed = numbers(table, 'speed_mph')
  const delay = numbers(table, 'delay_s')
  const verdict = strings(table, 'verdict')
  const start = toServiceSeconds(day, 0)
  const out: Pings = { lines: [], dropped: [], jumps: [] }
  for (const { start: from, end } of groups(vid, stst)) {
    const line = emptyLine(runKey(vid[from]!, stst[from]!))
    for (let i = from; i < end; i++) {
      const t = start + at[i]! / 1000
      const isKept = verdict[i] === 'kept'
      if (isKept) push(line, t, pdist[i]!, speed[i]!, delay[i]!, t - line.t.at(-1)! > SILENCE_S)
      else out.dropped.push({ id: line.id, t, feet: pdist[i]!, verdict: verdict[i] as Verdict })
      const before = i > from ? start + at[i - 1]! / 1000 : Number.NaN
      if (t - before <= SILENCE_S && !(isKept && verdict[i - 1] === 'kept')) out.jumps.push([before, pdist[i - 1]!, t, pdist[i]!])
    }
    if (line.t.length > 0) out.lines.push(line)
  }
  return out
}

/** One bus leaving one stop. `place` is the stop's index on the pattern. */
export type Departure = { id: string; pid: number; place: number; t: number; delay: number; bracket: number; withdrawn: boolean }

export function readDepartures(table: Table, day: string): Departure[] {
  const vid = strings(table, 'vid')
  const stst = numbers(table, 'stst')
  const pid = numbers(table, 'pid')
  const place = numbers(table, 'place')
  const at = numbers(table, 'departed_at')
  const delay = numbers(table, 'delay_s')
  const bracket = numbers(table, 'bracket_s')
  const withdrawn = table.getChild('withdrawn')!
  const start = toServiceSeconds(day, 0)
  return Array.from(vid, (v, i) => ({
    id: runKey(v, stst[i]!),
    pid: pid[i]!,
    place: place[i]!,
    t: start + at[i]! / 1000,
    delay: delay[i]!,
    bracket: bracket[i]!,
    withdrawn: withdrawn.get(i) as boolean,
  }))
}

const FEET_A_MINUTE_TO_MPH = 60 / 5280

/** The route's other patterns, as lines through the stops they share with this one. A stretch off it is a break. */
export function sharedLines(departures: Departure[], stops: Stop[], pid: number): Line[] {
  const lines = new Map<string, { line: Line; last: Departure }>()
  for (const d of departures) {
    if (d.pid === pid || d.withdrawn) continue
    const known = lines.get(d.id)
    const feet = stops[d.place]!.pdist
    if (!known) {
      const line = emptyLine(d.id)
      push(line, d.t, feet, Number.NaN, d.delay, false)
      lines.set(d.id, { line, last: d })
      continue
    }
    if (d.place <= known.last.place) continue
    const minutes = (d.t - known.last.t) / 60
    const mph = minutes > 0 ? ((feet - stops[known.last.place]!.pdist) / minutes) * FEET_A_MINUTE_TO_MPH : Number.NaN
    push(known.line, d.t, feet, mph, d.delay, d.bracket > SILENCE_S || d.place - known.last.place > 3)
    known.last = d
  }
  return [...lines.values()].map(({ line }) => line).filter((line) => line.t.length > 1)
}

export type Due = {
  key: string
  pid: number
  stst: number
  kind: 'run' | 'missing' | 'maybe'
  tripId: string | null
  routePings: number
  place: number
  t: number
  estimated: boolean
}

export function readTimetable(table: Table): Due[] {
  const pid = numbers(table, 'pid')
  const stst = numbers(table, 'stst')
  const kind = strings(table, 'kind')
  const trip = strings(table, 'trip_id')
  const routePings = numbers(table, 'route_pings')
  const place = numbers(table, 'place')
  const due = numbers(table, 'due')
  const estimated = table.getChild('estimated')!
  return Array.from(kind, (k, i) => ({
    key: `${pid[i]}/${stst[i]}`,
    pid: pid[i]!,
    stst: stst[i]!,
    kind: k as Due['kind'],
    tripId: trip[i]!,
    routePings: routePings[i]!,
    place: place[i]!,
    t: due[i]!,
    estimated: estimated.get(i) as boolean,
  }))
}

export type Wait = {
  from: number
  to: number
  /** The bus that ends the wait, and the one that began it. */
  bus: Departure
  before: Departure
  /** The scheduled time between buses then, NaN when the timetable has none. */
  scheduled: number
  /** Buses of the timetable that ran and have no label at this stop inside the wait, so it may have been shorter. */
  unseen: number
  inHole: boolean
}

export type StopWaits = { waits: Wait[]; due: number[]; missing: Due[] }

/** The latest value at or before `at` in a sorted list, by index. -1 before the first. */
export function indexAt(sorted: ArrayLike<number>, at: number): number {
  let low = 0
  let high = sorted.length
  while (low < high) {
    const mid = (low + high) >> 1
    if (sorted[mid]! <= at) low = mid + 1
    else high = mid
  }
  return low - 1
}

/** The scheduled time between buses at `at`: the length of the timetable's interval that holds it. */
export function scheduledAt(due: number[], at: number): number {
  const i = indexAt(due, at)
  return i >= 0 && i + 1 < due.length ? due[i + 1]! - due[i]! : Number.NaN
}

const byPlace = <T extends { place: number }>(rows: T[], places: number): T[][] => {
  const out: T[][] = Array.from({ length: places }, () => [])
  for (const row of rows) out[row.place]!.push(row)
  return out
}

/** The waits between buses at every stop of the pattern, scheduled beside actual. */
export function waitsByStop(departures: Departure[], timetable: Due[], holes: { from: number; to: number }[], places: number): StopWaits[] {
  const passes = byPlace(departures.filter((d) => !d.withdrawn), places)
  const dues = byPlace(timetable, places)
  const delays = new Map<string, number>()
  const ranAt = new Map<string, Set<number>>()
  for (const d of departures) {
    if (d.withdrawn) continue
    const trip = `${d.pid}/${d.id.split('/')[1]}`
    if (!Number.isNaN(d.delay)) delays.set(trip, d.delay)
    let seen = ranAt.get(trip)
    if (!seen) ranAt.set(trip, (seen = new Set()))
    seen.add(d.place)
  }
  return passes.map((at, place) => {
    const buses = at.toSorted((a, b) => a.t - b.t)
    const trips = dues[place]!.toSorted((a, b) => a.t - b.t)
    const due = trips.map((d) => d.t)
    const unseen = trips
      .filter((d) => d.kind === 'run' && !ranAt.get(d.key)?.has(place))
      .map((d) => d.t + (delays.get(d.key) ?? 0))
      .toSorted((a, b) => a - b)
    const waits: Wait[] = []
    for (let i = 1; i < buses.length; i++) {
      const from = buses[i - 1]!.t
      const to = buses[i]!.t
      waits.push({
        from,
        to,
        bus: buses[i]!,
        before: buses[i - 1]!,
        scheduled: scheduledAt(due, (from + to) / 2),
        unseen: indexAt(unseen, to) - indexAt(unseen, from),
        inHole: holes.some((hole) => from < hole.to && to > hole.from),
      })
    }
    return { waits, due, missing: trips.filter((d) => d.kind !== 'run') }
  })
}

export const isBunched = (wait: Wait) => wait.to - wait.from <= BUNCHED_S
/** Over 15 minutes and over twice the timetable's own, in a stretch whose data is whole. */
export const isLongGap = (wait: Wait) =>
  !wait.inHole && wait.unseen === 0 && wait.to - wait.from > LONG_GAP_S && wait.to - wait.from > 2 * wait.scheduled

/**
 * How long a rider who turns up at any moment waits, on average: a long gap catches more riders, so it is the sum of
 * squares over twice the sum. Gaps over two hours are the night's, and are left out.
 */
export function averageWait(gaps: number[]): number {
  const used = gaps.filter((gap) => gap < BREAK_S)
  const total = used.reduce((sum, gap) => sum + gap, 0)
  return total > 0 ? used.reduce((sum, gap) => sum + gap * gap, 0) / (2 * total) : Number.NaN
}

export type SpeedBin = { from: number; to: number; mph: number; runs: number }

/** Speed along the road in even stretches: feet covered over time taken, by every kept piece of line in the window. */
export function speedAlong(lines: Line[], ln: number, [t0, t1]: readonly [number, number], bins = 40): SpeedBin[] {
  const width = ln / bins
  const seconds = new Float64Array(bins)
  const feet = new Float64Array(bins)
  const runs = new Uint32Array(bins)
  const lastRun = new Int32Array(bins).fill(-1)
  lines.forEach((line, run) => {
    for (let i = 1; i < line.t.length; i++) {
      const from = line.feet[i - 1]!
      const to = line.feet[i]!
      const took = line.t[i]! - line.t[i - 1]!
      if (Number.isNaN(took) || line.t[i]! < t0 || line.t[i - 1]! > t1) continue
      const first = Math.min(bins - 1, Math.floor(from / width))
      const last = Math.min(bins - 1, Math.floor(to / width))
      for (let bin = first; bin <= last; bin++) {
        const covered = Math.min(to, bin === bins - 1 ? Infinity : (bin + 1) * width) - Math.max(from, bin * width)
        feet[bin]! += covered
        seconds[bin]! += to > from ? (took * covered) / (to - from) : took
        if (lastRun[bin] !== run) {
          lastRun[bin] = run
          runs[bin]! += 1
        }
      }
    }
  })
  return Array.from(seconds, (s, i) => ({
    from: i * width,
    to: (i + 1) * width,
    mph: s > 0 ? (feet[i]! / s) * (3600 / 5280) : Number.NaN,
    runs: runs[i]!,
  }))
}
