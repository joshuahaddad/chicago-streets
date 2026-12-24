import assert from 'node:assert/strict'
import { test } from 'node:test'
import { type Departure, type Due, type Line, type Stop, averageWait, isBunched, isLongGap, sharedLines, speedAlong, waitsByStop } from '../../explorer/web/src/views/timespace/model.ts'

const left = (id: string, place: number, t: number, more: Partial<Departure> = {}): Departure => ({
  id,
  pid: 1,
  place,
  t,
  delay: 0,
  bracket: 30,
  withdrawn: false,
  ...more,
})
const due = (stst: number, place: number, t: number, kind: Due['kind'] = 'run'): Due => ({
  key: `1/${stst}`,
  pid: 1,
  stst,
  kind,
  tripId: null,
  routePings: Number.NaN,
  place,
  t,
  estimated: false,
})

test('a wait is unsure when a bus due inside it ran without a time at the stop, or a hole crosses it', () => {
  const departures = [left('a/0', 0, 0), left('b/600', 1, 700), left('c/1200', 0, 1200), left('d/1800', 0, 1800)]
  const timetable = [due(0, 0, 0), due(600, 0, 600), due(1200, 0, 1200), due(1800, 0, 1800)]

  const [first] = waitsByStop(departures, timetable, [{ from: 1500, to: 1600 }], 2)

  assert.deepEqual(first!.waits.map((w) => [w.from, w.to, w.unseen, w.inHole, w.scheduled]), [
    [0, 1200, 1, false, 600],
    [1200, 1800, 0, true, 600],
  ])
})

test('a withdrawn departure neither ends a wait nor counts as seen', () => {
  const departures = [left('a/0', 0, 0), left('b/600', 0, 600, { withdrawn: true }), left('c/1200', 0, 1200)]

  const [first] = waitsByStop(departures, [due(0, 0, 0), due(600, 0, 600), due(1200, 0, 1200)], [], 1)

  assert.deepEqual(first!.waits.map((w) => [w.to, w.unseen]), [[1200, 1]])
})

test('a missing trip is due but never unseen, so the gap it leaves counts', () => {
  const departures = [left('a/0', 0, 0), left('c/1800', 0, 2000)]
  const [first] = waitsByStop(departures, [due(0, 0, 0), due(900, 0, 900, 'missing'), due(1800, 0, 1800)], [], 1)

  assert.equal(first!.missing.length, 1)
  assert.equal(isLongGap(first!.waits[0]!), true)
  assert.equal(isBunched(first!.waits[0]!), false)
})

test('uneven buses make a longer average wait than even ones, and a night without buses is left out', () => {
  assert.equal(averageWait([600, 600]), 300)
  assert.equal(averageWait([60, 1140, 9000]), (60 ** 2 + 1140 ** 2) / 2400)
})

test('speed along the road shares a piece of line out by distance, and time standing still counts', () => {
  const line: Line = { id: 'a', t: [0, 60, 120, Number.NaN, 400, 460], feet: [0, 1000, 1000, Number.NaN, 1500, 2000], speed: [], delay: [], silences: [] }

  const [near, far] = speedAlong([line], 2000, [0, 1000], 2)

  assert.ok(Math.abs(near!.mph - (1000 / 60) * (3600 / 5280)) < 1e-9)
  assert.ok(Math.abs(far!.mph - (500 / 120) * (3600 / 5280)) < 1e-9)
  assert.equal(far!.runs, 1)
})

test('another pattern is a line where the stops are shared, and breaks where it leaves the road', () => {
  const stops: Stop[] = [0, 1, 2, 3, 4, 5].map((i) => ({ stpid: String(i), stpnm: String(i), pdist: i * 1000 }))
  const other = (place: number, t: number) => left('x/0', place, t, { pid: 2 })

  const [line, ...rest] = sharedLines([other(0, 0), other(1, 60), other(5, 400), left('mine/0', 0, 0)], stops, 1)

  assert.equal(rest.length, 0)
  assert.deepEqual(line!.feet, [0, 1000, Number.NaN, 5000])
  assert.deepEqual(line!.silences, [[60, 1000, 400, 5000]])
})
