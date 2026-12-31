import { extent } from '@/lib/scale'
import type { Verdict } from '@/lib/tokens'
import type { Pattern, PatternPoint } from '@/lib/types'

/** Made-up data for this page. None of it came from a bus. */
function random(seed: number) {
  let state = seed
  return () => {
    state = (state * 1_664_525 + 1_013_904_223) % 4_294_967_296
    return state / 4_294_967_296
  }
}

const WEST = -87.7
const EAST = -87.63
const LAT = 41.91
const FEET = 19_000
const STOPS = 30

const points: PatternPoint[] = Array.from({ length: STOPS }, (_, i) => {
  const share = i / (STOPS - 1)
  return {
    seq: i + 1,
    typ: 'S',
    stpid: `fake-${i + 1}`,
    stpnm: `Made-up stop ${i + 1}`,
    lon: WEST + share * (EAST - WEST),
    lat: LAT - Math.max(0, share - 0.6) * 0.05,
    pdist: Math.round(share * FEET),
  }
})

export const fakePattern: Pattern = {
  pid: 99_001,
  version: 0,
  versions: [0],
  rtdir: 'Eastbound',
  ln: FEET,
  points,
}

export function placeAt(feet: number): [number, number] {
  const share = Math.min(1, Math.max(0, feet / FEET))
  return [WEST + share * (EAST - WEST), LAT - Math.max(0, share - 0.6) * 0.05]
}

export type FakePing = { lon: number; lat: number; verdict: Verdict; speed: number; t: number; pdist: number }

const SET_ASIDE: Verdict[] = ['before_start', 'off_start', 'stale', 'backward', 'too_fast', 'no_pattern']

/** One run's pings, 30 s apart, with a few set aside. */
export const fakePings: FakePing[] = (() => {
  const next = random(7)
  const pings: FakePing[] = []
  let feet = 0
  for (let i = 0; i < 90 && feet < FEET; i++) {
    const speed = next() < 0.2 ? 0 : 2 + next() * 9
    feet += speed * 44
    const set = i % 9 === 4 ? SET_ASIDE[(i / 9) | 0] : undefined
    const off = set === 'backward' ? -2200 : set === 'too_fast' ? 3200 : 0
    const [lon, lat] = placeAt(feet + off)
    pings.push({ lon, lat: lat + (set ? 0.002 : 0), verdict: set ?? 'kept', speed, t: 25_200 + i * 30, pdist: Math.max(0, feet + off) })
  }
  return pings
})()

export type FakeRun = { id: string; t: Float64Array; feet: Float64Array; speed: Float64Array }

/** 250 runs of 200 pings each: the 50,000 points a time-space chart has to cope with. */
export const fakeRuns: FakeRun[] = (() => {
  const next = random(42)
  return Array.from({ length: 250 }, (_, r) => {
    const t = new Float64Array(200)
    const feet = new Float64Array(200)
    const speed = new Float64Array(200)
    const start = 18_000 + r * 270 + next() * 200
    let at = 0
    for (let i = 0; i < 200; i++) {
      const rush = 1 - 0.45 * Math.exp(-(((start + i * 15 - 61_000) / 6000) ** 2))
      speed[i] = next() < 0.12 ? 0 : (2 + next() * 12) * rush
      at = Math.min(FEET, at + speed[i]! * 22)
      t[i] = start + i * 15
      feet[i] = at
    }
    return { id: `run ${r + 1}`, t, feet, speed }
  })
})()

export const fakeDomain = extent(...fakeRuns.map((run) => run.t))!

export const fakeRoutes = Array.from({ length: 24 }, (_, i) => `Fake ${i + 1}`)
export const fakeHours = Array.from({ length: 24 }, (_, i) => `${String(i + 4).padStart(2, '0')}:00`)
export const fakeShares: (number | null)[][] = (() => {
  const next = random(3)
  return fakeRoutes.map((_, r) =>
    fakeHours.map((_h, h) => (r % 7 === 3 && h > 19 ? null : Math.min(1, next() ** 3 + (r === 9 && h > 8 && h < 14 ? 0.6 : 0)))),
  )
})()

export type FakeRow = { id: string; route: string; pings: number; delay: number | null; verdict: Verdict }
export const fakeRows: FakeRow[] = (() => {
  const next = random(11)
  return Array.from({ length: 20_000 }, (_, i) => ({
    id: `fake-${String(i + 1).padStart(5, '0')}`,
    route: fakeRoutes[Math.floor(next() * fakeRoutes.length)]!,
    pings: 20 + Math.floor(next() * 160),
    delay: next() < 0.05 ? null : Math.round((next() - 0.35) * 1200),
    verdict: next() < 0.9 ? 'kept' : SET_ASIDE[Math.floor(next() * 6)]!,
  }))
})()
