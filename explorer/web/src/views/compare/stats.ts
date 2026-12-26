/** Grouping runs by hour and day, and how much there is behind each number. */
import { HOUR } from '../../lib/time.ts'

/** Fewer runs than this behind a number, and it is drawn as unsure. */
export const FEW = 3

export function quantile(sorted: ArrayLike<number>, share: number): number {
  if (sorted.length === 0) return Number.NaN
  const at = (sorted.length - 1) * share
  const low = Math.floor(at)
  const high = Math.min(sorted.length - 1, low + 1)
  return sorted[low]! + (sorted[high]! - sorted[low]!) * (at - low)
}

export type Summary = { n: number; low: number; mid: number; high: number }

/** The count, median, 10th and 90th percentiles. */
export function summarise(values: number[]): Summary {
  const sorted = values.filter((v) => !Number.isNaN(v)).toSorted((a, b) => a - b)
  return { n: sorted.length, low: quantile(sorted, 0.1), mid: quantile(sorted, 0.5), high: quantile(sorted, 0.9) }
}

/** Values collected under a text key, summed up once each. */
export function summariesBy<T>(rows: Iterable<T>, key: (row: T) => string | undefined, value: (row: T) => number): Map<string, Summary> {
  const groups = new Map<string, number[]>()
  for (const row of rows) {
    const k = key(row)
    if (k === undefined) continue
    const known = groups.get(k)
    if (known) known.push(value(row))
    else groups.set(k, [value(row)])
  }
  return new Map([...groups].map(([k, values]) => [k, summarise(values)]))
}

export const hourOf = (seconds: number) => Math.floor(seconds / HOUR)

/** How much of a heatmap cell to fill: all of it from `full` runs up, and never too little to see. */
export const weightOf = (n: number, full: number) => Math.min(1, Math.max(0.35, Math.sqrt(n / full)))

/** The average wait of a rider who turns up at any moment in each hour, from one day's departures in order. */
export function waitsByHour(times: number[], skip: (from: number, to: number) => boolean): Map<number, number> {
  const waited = new Map<number, { area: number; seconds: number }>()
  for (let i = 1; i < times.length; i++) {
    const from = times[i - 1]!
    const to = times[i]!
    if (to - from > 2 * HOUR || skip(from, to)) continue
    for (let hour = hourOf(from); hour * HOUR < to; hour++) {
      const start = Math.max(from, hour * HOUR)
      const end = Math.min(to, (hour + 1) * HOUR)
      const known = waited.get(hour) ?? { area: 0, seconds: 0 }
      known.area += ((to - start) ** 2 - (to - end) ** 2) / 2
      known.seconds += end - start
      waited.set(hour, known)
    }
  }
  return new Map([...waited].filter(([, w]) => w.seconds >= HOUR / 2).map(([hour, w]) => [hour, w.area / w.seconds]))
}
