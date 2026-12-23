/**
 * Where each bus is at a moment, from its pings. At a ping a bus is exactly where CTA put it, and
 * between two pings it moves along its pattern's line. After a silence it stays where it was last
 * heard, because where it went isn't known.
 */

/** As in explorer/server/views/replay.py. */
export const QUIET_AFTER_S = 120
export const GONE_AFTER_S = 900
/** Farther than this from the place its pdist says, a bus isn't on its line. */
export const OFF_LINE_FT = 500
/** The labeller's cap, 70 mph. Faster than this isn't a drive, so it isn't drawn as one. */
const MAX_FT_PER_S = (70 * 5280) / 3600
export const FT_PER_DEGREE = 364_000
export const LON_SCALE = Math.cos((41.88 * Math.PI) / 180)

type Column = Float64Array | Int32Array | Float32Array

/** The points of pattern versions, one after another. `ranges` says where each one's are. */
export type Lines = {
  ranges: Map<number, { start: number; end: number; pid: number; version: number }>
  lon: Column
  lat: Column
  pdist: Column
}

/** Pings by bus and time. Bus `b` has the rows from `starts[b]` up to `starts[b + 1]`. */
export type Pings = {
  starts: Int32Array
  s: Column
  lon: Column
  lat: Column
  hdg: Column
  pdist: Column
  /** NaN without a stored pattern. */
  line: Column
  placeError: Column
  shown: Column
}

const HOLD = 0
const STRAIGHT = 1
const ALONG = 2

export type Track = Pings & {
  /** How a bus gets from each ping to its next one. */
  mode: Uint8Array
}

export const feetApart = (lon: number, lat: number, toLon: number, toLat: number): number =>
  Math.hypot((toLat - lat) * FT_PER_DEGREE, (toLon - lon) * FT_PER_DEGREE * LON_SCALE)

/** Writes the place `pdist` feet along a line. False when the line isn't known. */
export function placeOnLine(lines: Lines, line: number, pdist: number, out: Place): boolean {
  const range = lines.ranges.get(line)
  if (!range) return false
  let low = range.start
  let high = range.end - 1
  while (high - low > 1) {
    const middle = (low + high) >> 1
    if (lines.pdist[middle]! <= pdist) low = middle
    else high = middle
  }
  const from = lines.pdist[low]!
  const span = lines.pdist[high]! - from
  const share = span > 0 ? Math.min(1, Math.max(0, (pdist - from) / span)) : 0
  out.lon = lines.lon[low]! + (lines.lon[high]! - lines.lon[low]!) * share
  out.lat = lines.lat[low]! + (lines.lat[high]! - lines.lat[low]!) * share
  return true
}

function modeOf(pings: Pings, lines: Lines, i: number): number {
  const seconds = pings.s[i + 1]! - pings.s[i]!
  if (seconds > QUIET_AFTER_S || seconds <= 0) return HOLD
  const reach = MAX_FT_PER_S * seconds
  if (feetApart(pings.lon[i]!, pings.lat[i]!, pings.lon[i + 1]!, pings.lat[i + 1]!) > reach) return HOLD
  const onLine =
    pings.line[i] === pings.line[i + 1] &&
    lines.ranges.has(pings.line[i]!) &&
    pings.placeError[i]! <= OFF_LINE_FT &&
    pings.placeError[i + 1]! <= OFF_LINE_FT &&
    Math.abs(pings.pdist[i + 1]! - pings.pdist[i]!) <= reach
  return onLine ? ALONG : STRAIGHT
}

export function trackOf(pings: Pings, lines: Lines): Track {
  const mode = new Uint8Array(pings.s.length)
  for (let bus = 0; bus + 1 < pings.starts.length; bus++) {
    for (let i = pings.starts[bus]!; i + 1 < pings.starts[bus + 1]!; i++) mode[i] = modeOf(pings, lines, i)
  }
  return { ...pings, mode }
}

/** The bus's newest ping at or before `s`, or -1. */
export function pingAt(track: Track, bus: number, s: number): number {
  let low = track.starts[bus]!
  let high = track.starts[bus + 1]! - 1
  if (low > high || track.s[low]! > s) return -1
  while (low < high) {
    const middle = (low + high + 1) >> 1
    if (track.s[middle]! <= s) low = middle
    else high = middle - 1
  }
  return low
}

export type Place = { lon: number; lat: number }

const from: Place = { lon: 0, lat: 0 }
const to: Place = { lon: 0, lat: 0 }
const at: Place = { lon: 0, lat: 0 }

/** Writes where a bus whose newest ping is `i` is at `s`. */
export function placeAt(track: Track, lines: Lines, i: number, s: number, out: Place): void {
  const { lon, lat, mode } = track
  out.lon = lon[i]!
  out.lat = lat[i]!
  if (mode[i] === HOLD) return
  const share = (s - track.s[i]!) / (track.s[i + 1]! - track.s[i]!)
  if (mode[i] === STRAIGHT) {
    out.lon += (lon[i + 1]! - lon[i]!) * share
    out.lat += (lat[i + 1]! - lat[i]!) * share
    return
  }
  // Both pings are a little off the line. Easing from one offset to the other goes through both.
  const line = track.line[i]!
  placeOnLine(lines, line, track.pdist[i]!, from)
  placeOnLine(lines, line, track.pdist[i + 1]!, to)
  placeOnLine(lines, line, pdistAt(track, i, s), at)
  out.lon = at.lon + (lon[i]! - from.lon) * (1 - share) + (lon[i + 1]! - to.lon) * share
  out.lat = at.lat + (lat[i]! - from.lat) * (1 - share) + (lat[i + 1]! - to.lat) * share
}

/** How far along its pattern a bus is at `s`. */
export function pdistAt(track: Track, i: number, s: number): number {
  const here = track.pdist[i]!
  if (track.mode[i] === HOLD || track.line[i] !== track.line[i + 1]) return here
  return here + ((track.pdist[i + 1]! - here) * (s - track.s[i]!)) / (track.s[i + 1]! - track.s[i]!)
}

/** Degrees clockwise from north, turning the short way between two pings. */
export function headingAt(track: Track, i: number, s: number): number {
  const here = track.hdg[i]!
  if (track.mode[i] === HOLD) return here
  const turn = ((track.hdg[i + 1]! - here + 540) % 360) - 180
  return here + (turn * (s - track.s[i]!)) / (track.s[i + 1]! - track.s[i]!)
}

/**
 * The bus's newest ping at the earlier moment `s`, when it drove from there to its ping `later`
 * without a jump. Otherwise -1, so a trail stops at a silence.
 */
export function moved(track: Track, bus: number, s: number, later: number): number {
  let i = later
  while (track.s[i]! > s) {
    i--
    if (i < track.starts[bus]! || track.mode[i] === HOLD) return -1
  }
  return i
}

/** Seconds from the first of the pings in a row that have ping `i`'s place, up to `s`. */
export function sameFor(track: Track, bus: number, i: number, s: number): number {
  let first = i
  while (first > track.starts[bus]! && track.lon[first - 1] === track.lon[i] && track.lat[first - 1] === track.lat[i]) first--
  return s - track.s[first]!
}
