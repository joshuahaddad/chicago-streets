/**
 * Every colour that means something. Views import these and never write a hex themselves.
 *
 * Verdicts are drawn with a shape as well as a colour. Hue gives the reason's family: blue kept,
 * earth for a bus that hasn't begun its trip, purple and rose for a reading that can't be right,
 * grey for no pattern to judge by. The six hues pass the colour-blind and normal-vision floors for
 * every pair, and the shape carries the light ones that sit under 3:1 on white.
 */
export const VERDICTS = ['kept', 'before_start', 'off_start', 'stale', 'backward', 'too_fast', 'no_pattern'] as const
export type Verdict = (typeof VERDICTS)[number]

export type Shape = 'circle' | 'square' | 'diamond' | 'triangle' | 'triangle-down' | 'ring' | 'cross'

export const verdictStyle: Record<Verdict, { color: string; shape: Shape; label: string; meaning: string }> = {
  kept: { color: '#257de0', shape: 'circle', label: 'Kept', meaning: 'Used for the label' },
  before_start: { color: '#d08a2e', shape: 'square', label: 'Before start', meaning: 'Before the trip began: mostly a bus waiting at the first stop' },
  off_start: { color: '#8a4f14', shape: 'diamond', label: 'Off start', meaning: 'At or before the first stop, but over 1,500 ft from it' },
  stale: { color: '#64309a', shape: 'ring', label: 'Stale', meaning: 'Distance frozen after a silence' },
  backward: { color: '#c795e8', shape: 'triangle-down', label: 'Backward', meaning: 'Behind the farthest point reached' },
  too_fast: { color: '#c0508a', shape: 'triangle', label: 'Too fast', meaning: 'Over 70 mph from the last kept ping' },
  no_pattern: { color: '#818b98', shape: 'cross', label: 'No pattern', meaning: 'No stored version of its pattern' },
}

/** An unknown verdict reads as `no_pattern` rather than breaking a view. */
export const verdictOf = (name: string | null | undefined) => verdictStyle[name as Verdict] ?? verdictStyle.no_pattern

export const MISSING_COLOR = '#afb8c1'

type Step = { upTo: number; color: string; label: string }

/** Speed in mph: one blue ramp, darker is faster. */
export const speedSteps: Step[] = [
  { upTo: 5, color: '#6aabf1', label: '0–5 mph' },
  { upTo: 12, color: '#338ced', label: '5–12' },
  { upTo: 20, color: '#2370cd', label: '12–20' },
  { upTo: 35, color: '#1757ac', label: '20–35' },
  { upTo: Infinity, color: '#0e3d7e', label: 'over 35' },
]

/** Departure less schedule, in seconds: blue early, grey on time, earth late. */
export const delaySteps: Step[] = [
  { upTo: -300, color: '#1757ac', label: '5+ min early' },
  { upTo: -60, color: '#6aabf1', label: '1–5 min early' },
  { upTo: 60, color: '#b1b8c0', label: 'within 1 min' },
  { upTo: 300, color: '#e0ae66', label: '1–5 min late' },
  { upTo: 900, color: '#c07a22', label: '5–15 min late' },
  { upTo: Infinity, color: '#7a430d', label: '15+ min late' },
]

/** Seconds between the two pings a label lies between: one purple ramp, darker is less certain. */
export const bracketSteps: Step[] = [
  { upTo: 60, color: '#b79ade', label: 'up to 60 s' },
  { upTo: 120, color: '#9169c9', label: '60–120 s' },
  { upTo: 600, color: '#6d42ab', label: '2–10 min' },
  { upTo: Infinity, color: '#46237d', label: 'over 10 min' },
]

const step = (steps: Step[]) => (value: number | null | undefined) =>
  value === null || value === undefined || Number.isNaN(value)
    ? MISSING_COLOR
    : (steps.find((s) => value <= s.upTo) ?? steps.at(-1)!).color

export const speedColor = step(speedSteps)
export const delayColor = step(delaySteps)
export const bracketColor = step(bracketSteps)

/** Blue ramp for a heatmap's magnitude, near zero to most. */
export const heatRamp = ['#e6f0fc', '#cce3fd', '#9dc8f7', '#6aabf1', '#338ced', '#2370cd', '#1757ac', '#0e3d7e'] as const

/** A share from 0 to 1 as a step of the heat ramp. */
export const heatColor = (share: number | null | undefined): string =>
  share === null || share === undefined || Number.isNaN(share)
    ? '#ffffff'
    : heatRamp[Math.min(heatRamp.length - 1, Math.max(0, Math.floor(share * heatRamp.length)))]!

/** Series that are only identities (one day against another): at most these three, in this order. */
export const seriesColors = ['#257de0', '#8a4f14', '#c0508a'] as const

export const ink = {
  text: '#1f2328',
  muted: '#59636e',
  grid: '#e7eaee',
  axis: '#c4ccd4',
  surface: '#ffffff',
  pattern: '#59636e',
  selected: '#1f2328',
} as const

const parsed = new Map<string, [number, number, number]>()

/** A hex as the RGBA array deck.gl wants. */
export function rgba(hex: string, alpha = 255): [number, number, number, number] {
  let rgb = parsed.get(hex)
  if (!rgb) {
    const n = Number.parseInt(hex.slice(1), 16)
    rgb = [n >> 16, (n >> 8) & 255, n & 255]
    parsed.set(hex, rgb)
  }
  return [rgb[0], rgb[1], rgb[2], alpha]
}
