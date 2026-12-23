/** Deciding which days ran the same trip, and how far each day strayed from the rest. */
import { summarise } from './stats.ts'

export type TripStop = { place: number; arrived: number; left: number; due: number; bracket: number }
/** One bus on the trip on one day. Times are seconds since the scheduled start. */
export type TripRun = { day: string; vid: string; stops: TripStop[] }

/** Timetables closer than this at every stop they share are one: a feed can round a time differently. */
const SAME_DUE_S = 60

const isSame = (a: Map<number, number>, b: Map<number, number>) => {
  let shared = 0
  for (const [place, due] of a) {
    const other = b.get(place)
    if (other === undefined) continue
    if (Math.abs(due - other) > SAME_DUE_S) return false
    shared += 1
  }
  return shared > 0
}

export type Timetable = { due: Map<number, number>; days: string[] }

/** The days grouped by timetable, most days first. A day whose run matched no trip has none, and is in `unknown`. */
export function groupByTimetable(runs: TripRun[]): { groups: Timetable[]; unknown: string[] } {
  const groups: Timetable[] = []
  const unknown = new Set<string>()
  for (const run of runs) {
    const due = new Map(run.stops.filter((s) => !Number.isNaN(s.due)).map((s) => [s.place, s.due]))
    if (due.size === 0) {
      unknown.add(run.day)
      continue
    }
    const known = groups.find((g) => isSame(due, g.due))
    if (known) {
      if (!known.days.includes(run.day)) known.days.push(run.day)
      for (const [place, at] of due) if (!known.due.has(place)) known.due.set(place, at)
    } else groups.push({ due, days: [run.day] })
  }
  return { groups: groups.toSorted((a, b) => b.days.length - a.days.length), unknown: [...unknown].filter((d) => !groups.some((g) => g.days.includes(d))) }
}

/** The median time each stop was left at, over the days. */
export function usualPath(runs: TripRun[]): Map<number, number> {
  const at = new Map<number, number[]>()
  for (const run of runs) {
    for (const stop of run.stops) {
      const known = at.get(stop.place)
      if (known) known.push(stop.left)
      else at.set(stop.place, [stop.left])
    }
  }
  return new Map([...at].map(([place, times]) => [place, summarise(times).mid]))
}

/** The most a run was off the usual path, with its sign, in seconds. */
export function farthestOff(run: TripRun, usual: Map<number, number>): number {
  let most = 0
  for (const stop of run.stops) {
    const off = stop.left - (usual.get(stop.place) ?? stop.left)
    if (Math.abs(off) > Math.abs(most)) most = off
  }
  return most
}
