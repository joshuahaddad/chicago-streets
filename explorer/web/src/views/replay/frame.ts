import { type Verdict, MISSING_COLOR, ink, delayColor, rgba, speedColor, verdictOf } from '@/lib/tokens'
import type { Chunk } from './data.ts'
import { type Lines, type Place, OFF_LINE_FT, QUIET_AFTER_S, headingAt, moved, pdistAt, pingAt, placeAt, placeOnLine, sameFor } from './motion.ts'

export type ColorBy = 'delay' | 'speed' | 'verdict'

/** Seconds a trail goes back, and between its joints. */
const TRAIL_S = 180
const JOINT_S = 15
const PIECES = TRAIL_S / JOINT_S

/** What a bus on the map is doing. */
export type Bus = {
  /** Its newest ping's row. */
  ping: number
  vid: string
  rt: string
  stst: number
  verdict: Verdict
  /** NaN when unknown. */
  delay: number
  speed: number
  /** Seconds since its newest ping. */
  age: number
  /** Seconds its pings have all said the same place. */
  same: number
  quiet: boolean
  placeError: number
  pdist: number
  line: number
  lon: number
  lat: number
}

/** The speed a bus drives at from this ping to its next, or NaN. */
const speedAfter = (chunk: Chunk, i: number) => (chunk.track.mode[i] === 0 ? Number.NaN : chunk.speed[i + 1]!)

export function busAt(chunk: Chunk, lines: Lines, bus: number, s: number): Bus | undefined {
  const { track } = chunk
  const ping = pingAt(track, bus, s)
  if (ping < 0) return undefined
  const age = s - track.s[ping]!
  if (age >= track.shown[ping]!) return undefined
  const place: Place = { lon: 0, lat: 0 }
  placeAt(track, lines, ping, s, place)
  return {
    ping,
    ...place,
    vid: chunk.vid.values[chunk.vid.code[ping]!]!,
    rt: chunk.rt.values[chunk.rt.code[ping]!]!,
    stst: chunk.stst[ping]!,
    verdict: chunk.verdict.values[chunk.verdict.code[ping]!] as Verdict,
    delay: chunk.delay[ping]!,
    speed: speedAfter(chunk, ping),
    age,
    same: sameFor(track, bus, ping, s),
    quiet: age >= QUIET_AFTER_S,
    placeError: track.placeError[ping]!,
    pdist: pdistAt(track, ping, s),
    line: track.line[ping]!,
  }
}

/** How many buses are drawn at `s`, and how many of those as silent. */
export function countBuses({ track, buses }: Chunk, s: number): { reporting: number; quiet: number } {
  const counts = { reporting: 0, quiet: 0 }
  for (let bus = 0; bus < buses; bus++) {
    const i = pingAt(track, bus, s)
    const age = i < 0 ? 0 : s - track.s[i]!
    if (i >= 0 && age < track.shown[i]!) counts[age >= QUIET_AFTER_S ? 'quiet' : 'reporting']++
  }
  return counts
}

/** The bus of a vehicle, or -1 when this chunk has none. */
export const busOf = (chunk: Chunk, vid: string): number => {
  const code = chunk.vid.values.indexOf(vid)
  if (code < 0) return -1
  const { starts } = chunk.track
  for (let bus = 0; bus < chunk.buses; bus++) if (chunk.vid.code[starts[bus]!] === code) return bus
  return -1
}

/** Pieces of line. `at` is the moment they were worked out for. */
export type Trails = { at: number; pieces: number; from: Float64Array; to: Float64Array; color: Uint8Array }

/** One moment as typed arrays for deck.gl. A bus keeps its index within a chunk. */
export type Frame = {
  buses: number
  place: Float64Array
  fill: Uint8Array
  line: Uint8Array
  radius: Float32Array
  angle: Float32Array
  arrow: Uint8Array
  trails: Trails
  /** From each trail's newest joint to its bus. */
  heads: Trails
  tethers: { from: [number, number]; to: [number, number] }[]
  /** Buses whose newest ping the labeller set aside. */
  setAside: (Place & { verdict: Verdict })[]
}

export function frameFor(chunk: Chunk): Frame {
  const n = chunk.buses
  return {
    buses: n,
    place: new Float64Array(n * 2),
    fill: new Uint8Array(n * 4),
    line: new Uint8Array(n * 4),
    radius: new Float32Array(n),
    angle: new Float32Array(n),
    arrow: new Uint8Array(n * 4),
    trails: trailsFor(n * PIECES),
    heads: trailsFor(n),
    tethers: [],
    setAside: [],
  }
}

const trailsFor = (pieces: number): Trails => ({
  at: Number.NaN,
  pieces: 0,
  from: new Float64Array(pieces * 2),
  to: new Float64Array(pieces * 2),
  color: new Uint8Array(pieces * 4),
})

const QUIET_INK = rgba(ink.muted)
/** A bus with nothing to colour by is a small dark dot. The grey steps are for on time. */
export const UNKNOWN_COLOR = ink.muted
const UNKNOWN_SIZE = 0.6

/** A colour for every ping, and 0 in place of its alpha when there is nothing to colour by. */
export function colorsOf(chunk: Chunk, by: ColorBy): Uint8Array {
  const out = new Uint8Array(chunk.rows * 4)
  for (let i = 0; i < chunk.rows; i++) {
    const color =
      by === 'delay'
        ? delayColor(chunk.delay[i])
        : by === 'speed'
          ? speedColor(speedAfter(chunk, i))
          : verdictOf(chunk.verdict.values[chunk.verdict.code[i]!]).color
    const known = color !== MISSING_COLOR
    const [r, g, b] = rgba(known ? color : UNKNOWN_COLOR)
    paint(out, i, r, g, b, known ? 1 : 0)
  }
  return out
}

const place: Place = { lon: 0, lat: 0 }
const joint: Place = { lon: 0, lat: 0 }

function paint(out: Uint8Array, at: number, r: number, g: number, b: number, alpha: number) {
  out[at * 4] = r
  out[at * 4 + 1] = g
  out[at * 4 + 2] = b
  out[at * 4 + 3] = alpha
}

function addPiece(out: Trails, from: Place, to: Place, colors: Uint8Array, ping: number, alpha: number) {
  const k = out.pieces++
  out.from[k * 2] = from.lon
  out.from[k * 2 + 1] = from.lat
  out.to[k * 2] = to.lon
  out.to[k * 2 + 1] = to.lat
  paint(out.color, k, colors[ping * 4]!, colors[ping * 4 + 1]!, colors[ping * 4 + 2]!, alpha)
}

/** Fills `frame` with every bus at `s`. The trails are only worked out again when `s` passes a joint. */
export function draw(frame: Frame, chunk: Chunk, lines: Lines, colors: Uint8Array, s: number): void {
  const { track } = chunk
  const { heads } = frame
  const newest = Math.floor(s / JOINT_S) * JOINT_S
  heads.at = s
  heads.pieces = 0
  if (frame.trails.at !== newest) frame.trails = trailsAt(frame.trails, chunk, lines, colors, newest)
  frame.tethers = []
  frame.setAside = []
  for (let bus = 0; bus < chunk.buses; bus++) {
    const i = pingAt(track, bus, s)
    const age = i < 0 ? 0 : s - track.s[i]!
    if (i < 0 || age >= track.shown[i]!) {
      frame.radius[bus] = 0
      paint(frame.fill, bus, 0, 0, 0, 0)
      paint(frame.line, bus, 0, 0, 0, 0)
      paint(frame.arrow, bus, 0, 0, 0, 0)
      continue
    }
    placeAt(track, lines, i, s, place)
    frame.place[bus * 2] = place.lon
    frame.place[bus * 2 + 1] = place.lat
    if (age >= QUIET_AFTER_S) {
      const left = 1 - (age - QUIET_AFTER_S) / Math.max(1, track.shown[i]! - QUIET_AFTER_S)
      frame.radius[bus] = 1
      paint(frame.fill, bus, 255, 255, 255, 90)
      paint(frame.line, bus, QUIET_INK[0], QUIET_INK[1], QUIET_INK[2], 90 + 150 * left)
      paint(frame.arrow, bus, 0, 0, 0, 0)
    } else {
      const known = colors[i * 4 + 3] === 1
      frame.radius[bus] = known ? 1 : UNKNOWN_SIZE
      paint(frame.fill, bus, colors[i * 4]!, colors[i * 4 + 1]!, colors[i * 4 + 2]!, 255)
      paint(frame.line, bus, 255, 255, 255, 255)
      paint(frame.arrow, bus, 255, 255, 255, known ? 255 : 0)
      frame.angle[bus] = -headingAt(track, i, s)
      const verdict = chunk.verdict.values[chunk.verdict.code[i]!] as Verdict
      if (verdict !== 'kept') frame.setAside.push({ ...place, verdict })
    }
    const before = moved(track, bus, newest, i)
    if (before >= 0) {
      placeAt(track, lines, before, newest, joint)
      addPiece(heads, joint, place, colors, i, TRAIL_ALPHA)
    }
    if (track.placeError[i]! > OFF_LINE_FT && placeOnLine(lines, track.line[i]!, pdistAt(track, i, s), joint)) {
      frame.tethers.push({ from: [place.lon, place.lat], to: [joint.lon, joint.lat] })
    }
  }
}

const TRAIL_ALPHA = 200

function trailsAt(out: Trails, chunk: Chunk, lines: Lines, colors: Uint8Array, newest: number): Trails {
  const { track } = chunk
  const next = { ...out, at: newest, pieces: 0 }
  for (let bus = 0; bus < chunk.buses; bus++) {
    let i = pingAt(track, bus, newest)
    if (i < 0 || newest - track.s[i]! > TRAIL_S) continue
    const ping = i
    placeAt(track, lines, i, newest, place)
    for (let k = 1; k < PIECES; k++) {
      const s = newest - k * JOINT_S
      i = moved(track, bus, s, i)
      if (i < 0) break
      placeAt(track, lines, i, s, joint)
      if (joint.lon !== place.lon || joint.lat !== place.lat) {
        addPiece(next, joint, place, colors, ping, TRAIL_ALPHA * (1 - k / PIECES))
      }
      place.lon = joint.lon
      place.lat = joint.lat
    }
  }
  return next
}
