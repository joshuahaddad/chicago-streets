import assert from 'node:assert/strict'
import { test } from 'node:test'
import { medianMiss, placeForecasts } from '../src/views/run/forecast.ts'
import { type Ping, type RunAnswer, busAt, droppedGroups, factsOf, modelOf, pingNear, placeOn, withLegs } from '../src/views/run/model.ts'

const DAY = '2026-12-17'
const START = Date.parse('2026-12-17T15:00:00Z') // 32,400 s into the service day
const points = [0, 1000, 3000].map((pdist, i) => ({
  seq: i + 1,
  typ: 'S' as const,
  stpid: `S${i}`,
  stpnm: `Stop ${i}`,
  lat: 41.8,
  lon: -87.7 + pdist / 100_000,
  pdist,
}))
const ping = (seconds: number, pdist: number, verdict: Ping['verdict'] = 'kept'): Ping => ({
  tmstmp: START + seconds * 1000, pid: 1, lat: 41.8, lon: -87.7, pdist, verdict, speed_mph: null, gap_s: null,
  place_error_ft: 0, stretch: 0, along: pdist, against: null,
})
const at = (seconds: number, feet: number, verdict?: Ping['verdict']): Ping => ({ ...ping(seconds, 0, verdict), lat: 41.8 + feet / 364_567 })
const pings = [ping(0, 0, 'before_start'), ping(30, 0), ping(90, 2000), ping(120, 1000, 'backward'), ping(150, 900, 'backward'), ping(450, 3000)]
const stretch = { pid: 1, version: 0, track: 0, since: START, offset: 0, rtdir: 'Eastbound', ln: 3000, points }
const model = modelOf({ day: DAY, run: {} as RunAnswer['run'], stretches: [stretch], pings, stops: [] })

test('a place on a line is between the points on either side, and at an end when past it', () => {
  assert.ok(Math.abs(placeOn(points, 2000)!.lon - -87.68) < 1e-9)
  assert.equal(placeOn(points, 9999)!.lon, points[2]!.lon)
  assert.equal(placeOn([], 5), undefined)
})

test('the bus is where the kept pings put it, whatever was dropped between them', () => {
  assert.ok(Math.abs(busAt(model, 32_460)!.lon - -87.69) < 1e-9)
  assert.equal(busAt(model, 32_410), undefined)
  assert.equal(busAt(model, 40_000), undefined)
})

test('silences, and the nearest ping within a minute, count every ping', () => {
  assert.deepEqual(model.silences, [{ from: 32_550, to: 32_850 }])
  assert.equal(pingNear(model, 32_524)!.tmstmp, START + 120_000)
  assert.equal(pingNear(model, 32_700), undefined)
})

test('a leg is timed by position, whatever pdist says', () => {
  const legs = withLegs([at(0, 0), at(30, 0), at(45, 1100, 'too_fast'), at(75, 1540)]).map((p) => p.leg)
  assert.deepEqual(legs.map((l) => l && [l.seconds, Math.round(l.mph)]), [undefined, [30, 0], [15, 50], [30, 10]])
})

test('a card sets every ping, kept or not, against the last kept one before it', () => {
  const facts = pings.map((p) => factsOf(model, p)).map(({ last, feet, mph }) => [last, feet, mph && Math.round(mph)])
  assert.deepEqual(facts, [
    [null, null, null],
    [null, null, null],
    [0, 2000, 23],
    [2000, -1000, -23],
    [2000, -1100, -12],
    [2000, 1000, 2],
  ])
})

test('a card has the numbers of a real ping that was too fast', () => {
  const real = { ...model, kept: [ping(0, 53_200)] }
  const { pdist, last, feet, mph } = factsOf(real, ping(15, 54_779, 'too_fast'))
  assert.deepEqual([pdist, last, feet, Math.round(mph!)], [54_779, 53_200, 1579, 72])
})

test('a card compares no distance across a change of pattern, and keeps the speed the labeller has there', () => {
  const changed = { ...ping(60, 300), pid: 2, stretch: 1, speed_mph: 9 }
  const { last, feet, mph } = factsOf({ ...model, kept: [ping(30, 2000), changed] }, changed)
  assert.deepEqual([last, feet, mph], [null, null, 9])
  assert.equal(factsOf({ ...model, kept: [ping(30, 2000)] }, { ...changed, verdict: 'too_fast', speed_mph: null }).mph, null)
})

test('dropped pings in a row with one verdict are one group', () => {
  assert.deepEqual(droppedGroups(pings).map((g) => [g.verdict, g.pings.length]), [['before_start', 1], ['backward', 2]])
})

test('a forecast puts a stop the bus passes twice at the pass its distance from the bus gives', () => {
  const twice = [...points, { ...points[1]!, seq: 4, pdist: 5000 }]
  const looped = modelOf({ day: DAY, run: {} as RunAnswer['run'], stretches: [{ ...stretch, points: twice }], pings, stops: [] })
  const predicted = (stpid: string, minutes: number, feet_away: number) => ({
    stpid,
    feet_away,
    at: START + minutes * 60_000,
    kind: 'arrival' as const,
  })
  const stops = [predicted('S2', 2, 2900), predicted('S1', 3, 900), predicted('S1', 5, 4900)]
  const [forecast] = placeForecasts(looped, { asks: [{ made_at: START, cta_at: START, delayed: false, stops }] })
  assert.deepEqual(forecast!.y, [100, 1000, 3000, 5000])
  assert.equal(medianMiss([forecast!], 0, 31), undefined)
})
