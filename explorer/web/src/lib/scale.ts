export type Domain = readonly [number, number]

export type Scale = {
  (value: number): number
  invert: (pixel: number) => number
}

/** A linear scale. An empty domain maps everything to the middle of the range. */
export function linear([d0, d1]: Domain, [r0, r1]: Domain): Scale {
  const span = d1 - d0
  const scale = (value: number) => (span === 0 ? (r0 + r1) / 2 : r0 + ((value - d0) / span) * (r1 - r0))
  scale.invert = (pixel: number) => (r1 === r0 ? d0 : d0 + ((pixel - r0) / (r1 - r0)) * span)
  return scale
}

/** Round numbers (1, 2 or 5 times a power of ten) inside a domain, about `count` of them. */
export function numberTicks([from, to]: Domain, count: number): number[] {
  const raw = (to - from) / Math.max(1, count)
  if (!(raw > 0)) return [from]
  const power = 10 ** Math.floor(Math.log10(raw))
  const step = power * ([1, 2, 5].find((m) => m * power >= raw) ?? 10)
  const ticks: number[] = []
  for (let i = Math.ceil(from / step); i * step <= to; i++) ticks.push(Number((i * step).toPrecision(12)))
  return ticks
}

/** The least and greatest finite values of some series, or undefined when there are none. */
export function extent(...series: ArrayLike<number>[]): [number, number] | undefined {
  let min = Infinity
  let max = -Infinity
  for (const values of series) {
    for (let i = 0; i < values.length; i++) {
      const v = values[i]!
      if (v < min) min = v
      if (v > max) max = v
    }
  }
  return min <= max ? [min, max] : undefined
}

export const clamp = (value: number, min: number, max: number): number => Math.min(max, Math.max(min, value))
