import assert from 'node:assert/strict'
import { test } from 'node:test'
import { lanesOf } from '../../explorer/web/src/views/compare/bus.ts'
import { quantile, summarise, waitsByHour, weightOf } from '../../explorer/web/src/views/compare/stats.ts'
import { type TripRun, farthestOff, groupByTimetable, usualPath } from '../../explorer/web/src/views/compare/trip.ts'

const never = () => false

test('a summary leaves NaN out and counts what is behind it', () => {
  assert.deepEqual(summarise([3, Number.NaN, 1, 2]), { n: 3, low: 1.2, mid: 2, high: 2.8 })
  assert.ok(Number.isNaN(quantile([], 0.5)))
  assert.equal(weightOf(20, 5), 1)
  assert.equal(weightOf(0, 5), 0.35)
})

test('the average wait of an hour counts each minute of the gap a rider could turn up in', () => {
  const even = waitsByHour([0, 600, 1200, 1800, 2400, 3000, 3600], never)
  const bunched = waitsByHour([0, 0, 1200, 1200, 2400, 2400, 3600], never)

  assert.equal(even.get(0), 300)
  assert.equal(bunched.get(0), 600)
})

test('a gap across a hole in the data is not a wait, and an hour with little left has none', () => {
  assert.equal(waitsByHour([0, 1200, 3600], (from) => from === 1200).has(0), false)
})

const trip = (day: string, due: number[], left: number[]): TripRun => ({
  day,
  vid: '1',
  stops: due.map((d, place) => ({ place, arrived: left[place]!, left: left[place]!, due: d, bracket: 30 })),
})

test('days with another timetable at the same start are not the same trip', () => {
  const { groups, unknown } = groupByTimetable([
    trip('mon', [0, 300], [0, 310]),
    trip('tue', [Number.NaN, 310], [0, 300]),
    trip('sat', [0, 200], [0, 210]),
    trip('wed', [Number.NaN, Number.NaN], [0, 300]),
  ])

  assert.deepEqual(groups.map((g) => g.days), [['mon', 'tue'], ['sat']])
  assert.deepEqual(unknown, ['wed'])
})

test('the odd day is the one farthest from the usual path, early or late', () => {
  const runs = [trip('a', [0, 300], [0, 300]), trip('b', [0, 300], [0, 310]), trip('c', [0, 300], [-90, 300])]

  assert.deepEqual(runs.map((r) => farthestOff(r, usualPath(runs))), [0, 10, -90])
})

const span = (day: string, from: number, to: number) => ({ day, from, to })

test('runs at the same time on one day are drawn beside each other', () => {
  const lanes = lanesOf([span('a', 0, 10), span('a', 5, 20), span('a', 12, 15), span('a', 30, 40), span('b', 45, 50)])

  assert.deepEqual(lanes.map((l) => [l.lane, l.lanes, l.overlaps]), [
    [0, 2, true],
    [1, 2, true],
    [0, 2, true],
    [0, 1, false],
    [0, 1, false],
  ])
})

test('a run that lasts into the next service day overlaps it, on a line of its own', () => {
  const lanes = lanesOf([span('a', 0, 20), span('b', 15, 30), span('b', 40, 50)])

  assert.deepEqual(lanes.map((l) => [l.lane, l.lanes, l.overlaps]), [
    [0, 1, true],
    [0, 1, true],
    [0, 1, false],
  ])
})
