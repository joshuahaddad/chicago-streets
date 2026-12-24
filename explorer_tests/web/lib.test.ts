import assert from 'node:assert/strict'
import { afterEach, test } from 'node:test'
import { Table, tableFromArrays, tableToIPC, vectorFromArray, Float64, TimestampMillisecond, Utf8, Dictionary, Int32 } from 'apache-arrow'
import { groups, numbers, readArrow, strings } from '../../explorer/web/src/lib/arrow.ts'
import { formatDelay, formatDuration, formatPercent } from '../../explorer/web/src/lib/format.ts'
import { formatSelection, parseRunPath, parseSelection, readScope, viewHref } from '../../explorer/web/src/lib/links.ts'
import { defineParams, p, readParams, writeParams } from '../../explorer/web/src/lib/params.ts'
import { acquire, fetchQuery, invalidate } from '../../explorer/web/src/lib/query.ts'
import { linear, numberTicks } from '../../explorer/web/src/lib/scale.ts'
import { formatClock, formatServiceTime, fromServiceSeconds, serviceDayStart, timeTicks, toServiceSeconds } from '../../explorer/web/src/lib/time.ts'

const realFetch = globalThis.fetch
afterEach(() => {
  globalThis.fetch = realFetch
  invalidate('')
})
const tick = () => new Promise((resolve) => setTimeout(resolve, 5))

test('a service day starts at Chicago midnight, and an hour off it when the clocks change', () => {
  assert.equal(serviceDayStart('2026-12-17'), Date.parse('2026-12-17T06:00:00Z'))
  assert.equal(serviceDayStart('2026-07-01'), Date.parse('2026-07-01T05:00:00Z'))
  assert.equal(serviceDayStart('2026-11-01'), Date.parse('2026-11-01T06:00:00Z'))
  assert.equal(serviceDayStart('2027-03-14'), Date.parse('2027-03-14T05:00:00Z'))
})

test('service seconds pass 24:00 and survive the round trip', () => {
  const at = Date.parse('2026-12-18T08:34:00Z')
  assert.equal(toServiceSeconds('2026-12-17', at), 95_640)
  assert.equal(fromServiceSeconds('2026-12-17', 95_640), at)
  assert.equal(formatServiceTime(95_640), '02:34 +1')
  assert.equal(formatClock(at), '02:34')
  assert.equal(formatServiceTime(25_530.9, { withSeconds: true }), '07:05:30')
  assert.equal(formatServiceTime(-60), '23:59 −1')
})

test('ticks fall on round values inside the domain', () => {
  assert.deepEqual(timeTicks([25_000, 40_000], 5), [25_200, 28_800, 32_400, 36_000, 39_600])
  assert.deepEqual(numberTicks([0, 1], 5), [0, 0.2, 0.4, 0.6, 0.8, 1])
  assert.deepEqual(numberTicks([-120, 950], 4), [0, 500])
  assert.equal(linear([0, 10], [100, 0]).invert(25), 7.5)
})

test('numbers read as words', () => {
  assert.equal(formatDuration(3_599), '59 min 59 s')
  assert.equal(formatDuration(7_190), '2 h')
  assert.equal(formatDuration(null), '–')
  assert.equal(formatDelay(-45), '45 s early')
  assert.equal(formatDelay(150), '3 min late')
  assert.equal(formatPercent(0.058), '5.8%')
})

test('URL state round-trips, leaves defaults out and ignores junk', () => {
  const schema = defineParams({
    t: p.num(),
    speed: p.num(30),
    mode: p.oneOf(['speed', 'verdict'], 'speed'),
    days: p.list(),
    x: p.range(),
    cam: p.camera(),
  })
  const search = writeParams(schema, '?day=2026-12-17&speed=60', {
    t: 0,
    speed: 30,
    mode: 'verdict',
    days: ['2026-12-16', '2026-12-17'],
    x: [100, 200.5],
    cam: [-87.6500001, 41.88, 12],
  })
  assert.equal(search, '?day=2026-12-17&t=0&mode=verdict&days=2026-12-16,2026-12-17&x=100,200.5&cam=-87.65,41.88,12')
  const state = readParams(schema, search)
  assert.equal(state.t, 0)
  assert.equal(state.speed, 30)
  assert.deepEqual(state.x, [100, 200.5])
  assert.equal(readParams(schema, search).x, state.x)
  assert.deepEqual(readParams(schema, '?t=soon&mode=nope&x=1'), {
    t: undefined,
    speed: 30,
    mode: 'speed',
    days: [],
    x: undefined,
    cam: undefined,
  })
  assert.throws(() => defineParams({ day: p.str() }), /shared by every view/)
})

test('selections and links', () => {
  const run = { type: 'run', day: '2026-12-17', vid: '8270', stst: 56_430 } as const
  assert.equal(formatSelection(run), 'run:2026-12-17/8270/56430')
  assert.deepEqual(parseSelection('run:2026-12-17/8270/56430'), run)
  for (const bad of [null, '', 'run:8270', 'bus:1', 'pattern:x']) assert.equal(parseSelection(bad), null)
  assert.equal(viewHref('run', { day: run.day, rt: '49', sel: run }), '/run/2026-12-17/8270/56430?rt=49&sel=run:2026-12-17/8270/56430')
  assert.equal(viewHref('replay', { day: run.day, pid: 3932, params: { t: 5 } }), '/replay?day=2026-12-17&pid=3932&t=5')
  assert.deepEqual(parseRunPath('/run/2026-12-17/8270/56430'), { day: '2026-12-17', vid: '8270', stst: 56_430 })
  assert.deepEqual(readScope('/run/2026-12-17/8270/56430', '?day=2026-12-01&rt=49'), { day: '2026-12-17', rt: '49' })
})

test('an Arrow stream reads as plain columns, with NaN and null for what is missing', async () => {
  const table = new Table({
    vid: vectorFromArray(['1', '1', '2'], new Dictionary(new Utf8(), new Int32())),
    tmstmp: vectorFromArray([1_797_000_000_000, 1_797_000_030_000, 1_797_000_060_000], new TimestampMillisecond()),
    speed_mph: vectorFromArray([null, 12.5, null], new Float64()),
  })
  const read = await readArrow(new Response(tableToIPC(table, 'stream') as BodyInit))
  assert.deepEqual([...numbers(read, 'tmstmp')], [1_797_000_000_000, 1_797_000_030_000, 1_797_000_060_000])
  assert.deepEqual([...numbers(read, 'speed_mph')], [Number.NaN, 12.5, Number.NaN])
  assert.deepEqual(strings(read, 'vid'), ['1', '1', '2'])
  assert.deepEqual(groups(strings(read, 'vid')), [{ start: 0, end: 2 }, { start: 2, end: 3 }])
  assert.throws(() => numbers(tableFromArrays({ a: [1] }), 'b'), /There are: a/)
})

test('two callers share one request, and it is cancelled only when both leave', async () => {
  let calls = 0
  let cancelled = false
  globalThis.fetch = (_url, init) => {
    calls += 1
    return new Promise((_, reject) => {
      init?.signal?.addEventListener('abort', () => {
        cancelled = true
        reject(init.signal?.reason as Error)
      })
    })
  }
  const query = { url: '/api/slow', read: (r: Response) => r.json() as Promise<unknown> }
  const one = acquire(query)
  const two = acquire(query)
  one.release()
  one.release()
  await tick()
  assert.equal(cancelled, false)
  two.release()
  await tick()
  assert.equal(cancelled, true)
  assert.equal(calls, 1)
})

test('answers are cached until invalidated, errors never, and a 404 carries its detail', async () => {
  let calls = 0
  globalThis.fetch = async () => {
    calls += 1
    return calls === 1 ? Response.json({ detail: 'No such day' }, { status: 404 }) : Response.json({ calls })
  }
  const query = { url: '/api/days', read: (r: Response) => r.json() as Promise<unknown> }
  await assert.rejects(fetchQuery(query), { status: 404, message: 'No such day' })
  assert.deepEqual(await fetchQuery(query), { calls: 2 })
  assert.deepEqual(await fetchQuery(query), { calls: 2 })
  invalidate('/api/days')
  assert.deepEqual(await fetchQuery(query), { calls: 3 })
})
