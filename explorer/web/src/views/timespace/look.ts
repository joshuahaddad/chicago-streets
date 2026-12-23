import { rgba, seriesColors, verdictStyle } from '@/lib/tokens'

/** The width of the stop names, the same in both charts so their clocks line up. */
export const GUTTER = 184
export const BUNCHED_COLOR = seriesColors[2]
export const GAP_COLOR = verdictStyle.stale.color

export const wash = (hex: string, alpha: number) => `rgb(${rgba(hex).slice(0, 3).join(' ')} / ${alpha})`
