import type { Timeline } from './data.ts'

/** `share` is the greatest share of the buses that were silent. */
export type Outage = { from: number; to: number; share: number }

/** The stretches when at least 30% of the buses, and at least 5, were silent at once: a fault in the feed. */
export function outagesIn({ from, step, reporting, quiet }: Timeline): Outage[] {
  const found: Outage[] = []
  reporting.forEach((n, i) => {
    const silent = quiet[i]!
    const share = silent / Math.max(1, n + silent)
    if (silent < 5 || share < 0.3) return
    const at = from + i * step
    const last = found.at(-1)
    if (last?.to === at) {
      last.to = at + step
      last.share = Math.max(last.share, share)
    } else found.push({ from: at, to: at + step, share })
  })
  return found
}
