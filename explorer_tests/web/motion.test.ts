import assert from 'node:assert/strict'
import { test } from 'node:test'
import { type Lines, type Pings, type Place, feetApart, moved, pdistAt, pingAt, placeAt, sameFor, trackOf } from '../../explorer/web/src/views/replay/motion.ts'

// An L: 3,640 ft north, then 3,640 ft east.
const NORTH = 0.01
const CORNER = { lon: -87.7, lat: 41.88 + NORTH }
const EAST = 3640 / (364_000 * Math.cos((41.88 * Math.PI) / 180))
const lines: Lines = {
  ranges: new Map([[5, { start: 0, end: 3, pid: 1, version: 0 }]]),
  lon: Float64Array.of(-87.7, CORNER.lon, -87.7 + EAST),
  lat: Float64Array.of(41.88, CORNER.lat, CORNER.lat),
  pdist: Float64Array.of(0, 3640, 7280),
}

type Row = { s: number; pdist: number; lon?: number; lat?: number; line?: number; error?: number }

const onL = (pdist: number): Place =>
  pdist <= 3640 ? { lon: -87.7, lat: 41.88 + (pdist / 3640) * NORTH } : { lon: -87.7 + ((pdist - 3640) / 3640) * EAST, lat: CORNER.lat }

/** One bus whose pings lie on the L, unless a row says where. */
function track(rows: Row[], starts = [0, rows.length]) {
  const column = (get: (row: Row) => number) => Float64Array.from(rows, get)
  const pings: Pings = {
    starts: Int32Array.from(starts),
    s: column((r) => r.s),
    pdist: column((r) => r.pdist),
    lon: column((r) => r.lon ?? onL(r.pdist).lon),
    lat: column((r) => r.lat ?? onL(r.pdist).lat),
    hdg: column(() => 0),
    line: column((r) => r.line ?? 5),
    placeError: column((r) => r.error ?? 0),
    shown: column(() => 900),
  }
  return trackOf(pings, lines)
}

const at = (t: ReturnType<typeof track>, s: number, bus = 0): Place => {
  const place = { lon: 0, lat: 0 }
  placeAt(t, lines, pingAt(t, bus, s), s, place)
  return place
}
const near = (a: Place, b: Place, feet = 1) => assert.ok(feetApart(a.lon, a.lat, b.lon, b.lat) < feet, `${JSON.stringify(a)} isn't ${JSON.stringify(b)}`)

test('a bus turns the corner of its pattern and does not cut it', () => {
  const t = track([{ s: 0, pdist: 2640 }, { s: 40, pdist: 4640 }])
  near(at(t, 20), CORNER)
  assert.equal(pdistAt(t, 0, 20), 3640)
})

test('at a ping a bus is where the ping says, even off its line', () => {
  const off = { lon: -87.7008, lat: 41.884 }
  const t = track([{ s: 0, pdist: 1000 }, { s: 30, pdist: 1500, ...off, error: 220 }, { s: 60, pdist: 2000 }])
  near(at(t, 30), off)
  near(at(t, 29.999), off)
})

test('a bus stays where it was last heard through a silence, and then is at its next ping', () => {
  const t = track([{ s: 0, pdist: 0 }, { s: 121, pdist: 3640 }])
  near(at(t, 120.9), { lon: -87.7, lat: 41.88 })
  near(at(t, 121), CORNER)
})

test('a jump no bus can drive is not drawn as a drive', () => {
  const t = track([{ s: 0, pdist: 0 }, { s: 30, pdist: 3640 }])
  near(at(t, 29), { lon: -87.7, lat: 41.88 })
})

test('a pdist that says a bus is miles from its ping is not moved along', () => {
  const t = track([{ s: 0, pdist: 0, error: 9000 }, { s: 30, pdist: 3000 }])
  assert.equal(pdistAt(t, 0, 15), 0)
})

test('without a pattern in common a bus goes straight', () => {
  const t = track([{ s: 0, pdist: 2640 }, { s: 40, pdist: 4640, line: Number.NaN }])
  const [a, b] = [at(t, 0), at(t, 40)]
  near(at(t, 20), { lon: (a.lon + b.lon) / 2, lat: (a.lat + b.lat) / 2 })
})

test('one bus is never moved towards the next one', () => {
  const t = track([{ s: 0, pdist: 0 }, { s: 30, pdist: 1000 }], [0, 1, 2])
  near(at(t, 25), { lon: -87.7, lat: 41.88 })
  assert.equal(pingAt(t, 1, 25), -1)
})

test('a trail stops at a silence', () => {
  const t = track([{ s: 0, pdist: 0 }, { s: 30, pdist: 500 }, { s: 300, pdist: 1500 }, { s: 330, pdist: 2000 }])
  assert.equal(moved(t, 0, 310, 3), 2)
  assert.equal(moved(t, 0, 290, 3), -1)
  assert.equal(moved(t, 0, 10, 1), 0)
})

test('the time in one place counts from the first ping there', () => {
  const t = track([{ s: 0, pdist: 0 }, { s: 30, pdist: 500 }, { s: 60, pdist: 500 }, { s: 90, pdist: 500 }])
  assert.equal(sameFor(t, 0, 3, 100), 70)
  assert.equal(sameFor(t, 0, 0, 10), 10)
})
