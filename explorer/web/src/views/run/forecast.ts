import { type Model, type Stop, isLabelled } from './model.ts'

/** `GET /api/run/{day}/{vid}/{stst}/cta`: what CTA said each time it was asked about the run. */
export type CtaAnswer = {
  asks: {
    made_at: number
    cta_at: number
    delayed: boolean
    stops: { stpid: string; at: number; kind: 'arrival' | 'departure'; feet_away: number }[]
  }[]
}

export type ForecastStop = {
  stpid: string
  name: string
  at: number
  kind: 'arrival' | 'departure'
  along: number
  /** What the label says the bus did there, and CTA's time less that, in seconds. Null without a label. */
  actual: number | null
  miss_s: number | null
}

export type Forecast = {
  made_at: number
  delayed: boolean
  stops: ForecastStop[]
  /** The line to draw: from the bus when CTA made it, if it was on the trip by then, through each stop's time. */
  x: number[]
  y: number[]
  /** The stop each point of the line is at, undefined for the bus itself. */
  at: (ForecastStop | undefined)[]
}

type Candidate = { along: number; name: string }

const median = (values: number[]) => {
  const sorted = values.toSorted((a, b) => a - b)
  return sorted[sorted.length >> 1]
}

/** How far along the run the labels put the bus at a moment, or undefined outside its kept pings. */
function alongAt({ kept }: Model, epochMs: number): number | undefined {
  const next = kept.findIndex((p) => p.tmstmp >= epochMs)
  const [a, b] = [kept[next - 1], kept[next]]
  if (!a || !b) return undefined
  return a.along + ((epochMs - a.tmstmp) / (b.tmstmp - a.tmstmp)) * (b.along - a.along)
}

/**
 * CTA's forecasts, placed on the run's own axis. A stop's id alone can't say which of two visits, or which of two
 * patterns, CTA means. Its distance from the bus can: the visit chosen is the one that far ahead of where the bus was.
 */
export function placeForecasts(model: Model, { asks }: CtaAnswer): Forecast[] {
  const places = new Map<string, Candidate[]>()
  for (const { offset, points } of model.stretches) {
    for (const { stpid, stpnm, pdist } of points) {
      if (stpid === null) continue
      const known = places.get(stpid) ?? []
      if (!known.some((c) => Math.abs(c.along - offset - pdist) < 1)) known.push({ along: offset + pdist, name: stpnm ?? stpid })
      places.set(stpid, known)
    }
  }
  const labelAt = (stpid: string, along: number): Stop | undefined =>
    model.stops.find((s) => s.stpid === stpid && s.along !== null && Math.abs(s.along - along) < 1 && isLabelled(s))

  return asks.flatMap(({ made_at, cta_at, delayed, stops }): Forecast[] => {
    const sure = stops.flatMap((s) => {
      const found = places.get(s.stpid)
      return found?.length === 1 ? [found[0]!.along - s.feet_away] : []
    })
    const bus = median(sure) ?? alongAt(model, cta_at) ?? 0
    const placed = stops.flatMap((s): ForecastStop[] => {
      const [best] = (places.get(s.stpid) ?? []).toSorted((a, b) => Math.abs(a.along - bus - s.feet_away) - Math.abs(b.along - bus - s.feet_away))
      if (!best) return []
      const label = labelAt(s.stpid, best.along)
      const actual = label ? (s.kind === 'departure' ? label.departed_at : (label.arrived_at ?? label.departed_at)) : null
      return [{ ...s, ...best, actual, miss_s: actual === null ? null : (s.at - actual) / 1000 }]
    })
    if (placed.length === 0) return []
    // In the pattern's order, not the times': CTA can time a stop before the one ahead of it.
    placed.sort((a, b) => a.along - b.along)
    const first = model.stretches[0]?.offset ?? 0
    const onTrip = bus >= first && placed[0]!.kind === 'arrival'
    return [
      {
        made_at,
        delayed,
        stops: placed,
        x: [...(onTrip ? [model.sec(cta_at)] : []), ...placed.map((s) => model.sec(s.at))],
        y: [...(onTrip ? [bus] : []), ...placed.map((s) => s.along)],
        at: [...(onTrip ? [undefined] : []), ...placed],
      },
    ]
  })
}

/** The median size of CTA's miss, in seconds, for stops from `from` to `to` minutes ahead when asked. */
export function medianMiss(forecasts: Forecast[], from: number, to: number): number | undefined {
  return median(
    forecasts.flatMap((f) =>
      f.stops.flatMap((s) => {
        const ahead = (s.at - f.made_at) / 60_000
        // A stop the bus had already left when CTA was asked isn't a forecast.
        return s.miss_s === null || s.actual! < f.made_at || ahead < from || ahead >= to ? [] : [Math.abs(s.miss_s)]
      }),
    ),
  )
}
