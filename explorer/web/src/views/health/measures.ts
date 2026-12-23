import { formatCompact, formatDelay, formatDuration, formatNumber, formatPercent } from '@/lib/format'
import { delaySteps, heatRamp } from '@/lib/tokens'

export type By = 'day-hour' | 'route-day' | 'route-hour'

export type Figure = { bad: number | null; of: number | null; value: number | null; runs: number }
export type Overview = {
  days: { day: string; kind: string; exported: boolean }[]
  figures: (Figure & { measure: string; day: string })[]
}
export type Cell = Figure & { row: string; column: string | null; trips: number | null }
/** Answers say what they are for: while the next one loads, the last is still on screen. */
export type GridData = { measure: MeasureId; by: By; rows: string[]; columns: string[]; cells: Cell[] }
export type RunRow = { rt: string; vid: string; stst: number; bad: number; of: number; worst: number | null; at: number }
export type TripRow = {
  rt: string
  trip_id: string
  pid: number | null
  stst: number
  stops: number
  maybe_run: boolean
  route_pings: number
  vid: string | null
  run_stst: number | null
  at: number
}
export type Behind = { measure: MeasureId; total: number; rows: (RunRow | TripRow)[] }
type Extreme = { rt: string; vid: string; stst: number; value: number }
export type ShapeData = {
  name: ShapeName
  edges: number[]
  bins: { count: number; usual: number | null }[]
  count: number
  without: number
  others: number
  least: Extreme | null
  most: Extreme | null
}

type Scale = { breaks: number[]; colors: readonly string[]; labels: string[] }

export type Measure = {
  label: string
  /** The label where there is little room. */
  short?: string
  /** What it counts, out of what, and what puts something in an hour. */
  means: string
  /** What `bad` and `of` count, or nothing when they are seconds. */
  unit?: string
  scale: Scale
  format: (value: number | null) => string
  /** Of two values, which is worse: a share or the size of a delay when more, pings when fewer. */
  badness: (value: number) => number
  shape?: ShapeName
  /** Bins of the shape the measure counts as bad: over this edge, on either side when `both`. */
  over?: { edge: number; both?: boolean }
  /** The list behind a cell: what its runs are, and what the two figures of a row are called. */
  list: { title: string; order?: string; bad?: string; worst?: string; worstFormat?: (value: number | null) => string }
}

export type ShapeName = keyof typeof shapes

const ft = (feet: number) => (feet < 5280 ? `${formatNumber(feet)} ft` : `${formatNumber(feet / 5280)} mi`)

export const shapes = {
  bracket: { title: 'Brackets', of: 'departures', without: '', edge: formatDuration, value: formatDuration },
  delay: {
    title: 'Delays',
    of: 'departures',
    without: 'have no schedule',
    edge: formatDuration,
    value: (s: number) => `${formatDuration(Math.abs(s))} ${s < 0 ? 'early' : 'late'}`,
  },
  pattern_gap: { title: 'Time between pattern checks', of: 'departures', without: 'have no check before them', edge: formatDuration, value: formatDuration },
  withdrawn_after: { title: 'From a departure to its withdrawal', of: 'withdrawn labels', without: '', edge: formatDuration, value: formatDuration },
  speed: { title: 'Speeds between kept pings', of: 'pings', without: 'have no speed', edge: (v: number) => `${v} mph`, value: (v: number) => `${v.toFixed(1)} mph` },
  gap: { title: 'Time between a run’s pings', of: 'pings', without: 'are a run’s first', edge: formatDuration, value: formatDuration },
  place: { title: 'Place errors of kept pings', of: 'pings', without: '', edge: ft, value: (v: number) => ft(Math.round(v)) },
  run_missing: { title: 'Runs by the share of their stops with no label', of: 'runs', without: 'have no stored pattern', edge: (v: number) => formatPercent(v, 0), value: (v: number) => formatPercent(v, 0) },
} as const

const percentLabel = (share: number) => `${Number((share * 100).toFixed(3))}%`
const shares = (...breaks: number[]): Scale => ({ breaks, colors: heatRamp, labels: breaks.map(percentLabel) })
const [early5, early1, onTime, late1, late5, late15] = delaySteps.map((s) => s.color) as [string, string, string, string, string, string]

const share = (scale: Scale) => ({ scale, format: (v: number | null) => formatPercent(v), badness: (v: number) => v })

const dropped = (label: string, means: string, scale = shares(0.0005, 0.001, 0.0025, 0.005, 0.01, 0.03, 0.1)): Measure => ({
  label,
  means: `Share of all pings ${means}. By the time of the ping.`,
  unit: 'pings',
  ...share(scale),
  shape: 'speed',
  list: { title: 'runs with such pings', bad: 'Pings' },
})

const missing = (label: string, means: string): Measure => ({
  label,
  means: `Share of scheduled trips ${means}. By the trip’s start.`,
  unit: 'trips',
  ...share(shares(0.02, 0.04, 0.08, 0.12, 0.2, 0.4, 0.7)),
  list: { title: 'trips with no run', order: 'those with no sign of a run first' },
})

export const measures = {
  no_label: {
    label: 'Stops with no label',
    short: 'Stops unlabelled',
    means: 'Share of the stops on a run’s pattern that got no departure. By the hour the run was due to start.',
    unit: 'stops',
    ...share(shares(0.02, 0.04, 0.06, 0.08, 0.12, 0.2, 0.4)),
    shape: 'run_missing',
    list: { title: 'runs missing a stop', bad: 'Stops missing' },
  },
  bracket_120: {
    label: 'Brackets over 2 min',
    short: 'Brackets > 2 min',
    means: 'Share of departures placed between two pings more than 2 minutes apart. By the time of departure.',
    unit: 'departures',
    ...share(shares(0.005, 0.01, 0.02, 0.04, 0.08, 0.15, 0.3)),
    shape: 'bracket',
    over: { edge: 120 },
    list: { title: 'runs with a bracket over 2 min', bad: 'Departures', worst: 'Longest', worstFormat: formatDuration },
  },
  bracket_600: {
    label: 'Brackets over 10 min',
    short: 'Brackets > 10 min',
    means: 'Share of departures placed between two pings more than 10 minutes apart. By the time of departure.',
    unit: 'departures',
    ...share(shares(0.0025, 0.005, 0.01, 0.02, 0.05, 0.1, 0.2)),
    shape: 'bracket',
    over: { edge: 600 },
    list: { title: 'runs with a bracket over 10 min', bad: 'Departures', worst: 'Longest', worstFormat: formatDuration },
  },
  withdrawn: {
    label: 'Withdrawn labels',
    means: 'Share of labels whose newest version takes the departure back. By the time that was known.',
    unit: 'labels',
    ...share(shares(0.001, 0.005, 0.01, 0.05, 0.1, 0.2, 0.4)),
    shape: 'withdrawn_after',
    over: { edge: Number.NEGATIVE_INFINITY },
    list: { title: 'runs with withdrawn labels', bad: 'Labels' },
  },
  pattern_gap: {
    label: 'Pattern unchecked for 2 h',
    short: 'Pattern unchecked',
    means: 'Share of departures whose pattern wasn’t fetched for over 2 hours around them, of those fetched both before and after.',
    unit: 'departures',
    ...share(shares(0.001, 0.01, 0.05, 0.1, 0.25, 0.5, 0.75)),
    shape: 'pattern_gap',
    over: { edge: 7200 },
    list: { title: 'runs on an unchecked pattern', bad: 'Departures', worst: 'Longest', worstFormat: formatDuration },
  },
  delay_far: {
    label: 'Over 15 min off',
    means: 'Share of departures more than 15 minutes early or late, of those with a scheduled time. By the time of departure.',
    unit: 'departures',
    ...share(shares(0.01, 0.02, 0.04, 0.08, 0.15, 0.25, 0.5)),
    shape: 'delay',
    over: { edge: 900, both: true },
    list: { title: 'runs over 15 min off', order: 'the farthest first, minus being early', bad: 'Departures', worst: 'Farthest off', worstFormat: formatDuration },
  },
  delay_median: {
    label: 'Middle delay',
    means: 'The middle departure’s delay, of those with a scheduled time: minus is early. By the time of departure.',
    unit: 'departures over 15 min off',
    scale: {
      breaks: [-300, -60, 60, 300, 900],
      colors: [early5, early1, onTime, late1, late5, late15],
      labels: ['−5 min', '−1', '+1', '+5', '+15 min'],
    },
    format: formatDelay,
    badness: Math.abs,
    shape: 'delay',
    over: { edge: 900, both: true },
    list: { title: 'runs over 15 min off', order: 'the farthest first, minus being early', bad: 'Departures', worst: 'Farthest off', worstFormat: formatDuration },
  },
  no_trip: {
    label: 'Runs with no trip',
    means: 'Share of runs matched to no scheduled trip. Their labels have no delay. By the hour the run was due to start.',
    unit: 'runs',
    ...share(shares(0.01, 0.02, 0.05, 0.1, 0.25, 0.5, 0.75)),
    list: { title: 'runs with no trip', order: 'the most pings first', worst: 'Pings', worstFormat: formatNumber },
  },
  missing: missing('Trips with no run', 'that no run was matched to. Missing isn’t cancelled: some may have run'),
  missing_maybe: missing('May have run', 'with no run matched, where a run with no trip starts just when this one would'),
  missing_silent: missing('Route silent', 'with no run matched, on a route that sent nothing at the time, so it may have run unseen'),
  missing_heard: missing('No sign of it', 'with no run matched, though the route was heard: the likeliest not to have run'),
  pings: {
    label: 'Pings against normal',
    short: 'Pings heard',
    means: 'Pings heard, against the middle count of the other days of its kind at that hour.',
    unit: 'pings',
    scale: {
      breaks: [0.5, 0.8, 0.93, 1.07, 1.25],
      colors: [late15, late5, late1, onTime, early1, early5],
      labels: ['50%', '80%', '93%', '107%', '125%'],
    },
    format: (v) => formatPercent(v, 0),
    badness: (v) => Math.max(0, 1 - v),
    shape: 'gap',
    over: { edge: 120 },
    list: { title: 'runs heard', order: 'the longest silence first', worst: 'Silence', worstFormat: formatDuration },
  },
  silence: {
    label: 'Silences over 2 min',
    short: 'Silences > 2 min',
    means: 'Share of a run’s time spent in silences of over 2 minutes between two pings. By the time the silence began.',
    ...share(shares(0.01, 0.02, 0.03, 0.05, 0.1, 0.2, 0.4)),
    shape: 'gap',
    over: { edge: 120 },
    list: { title: 'runs that went silent', bad: 'Silent', worst: 'Longest', worstFormat: formatDuration },
  },
  dropped: dropped(
    'Pings set aside',
    'the labeller set aside as faulty. Those before a trip’s start aren’t counted: a bus waiting there isn’t a fault',
    shares(0.0025, 0.005, 0.0075, 0.01, 0.02, 0.05, 0.2),
  ),
  dropped_backward: dropped('Backward', 'behind the farthest point the run had reached', shares(0.0025, 0.005, 0.0075, 0.01, 0.02, 0.05, 0.2)),
  dropped_too_fast: dropped('Too fast', 'over 70 mph from the last kept ping'),
  dropped_stale: dropped('Stale', 'with the distance frozen after a silence'),
  dropped_off_start: dropped('Off start', 'at or before the first stop, but over 1,500 ft from it'),
  dropped_no_pattern: dropped('No pattern', 'on a pattern with no stored version'),
  dropped_before_start: dropped('Before start', 'before the trip’s start: mostly buses waiting at the first stop', shares(0.02, 0.04, 0.06, 0.08, 0.12, 0.2, 0.4)),
  place: {
    label: 'Place error over 300 ft',
    short: 'Place error',
    means: 'Share of kept pings over 300 ft from where their distance along the pattern puts them. By the time of the ping.',
    unit: 'pings',
    scale: shares(0.00025, 0.0005, 0.001, 0.002, 0.005, 0.02, 0.1),
    format: (v) => formatPercent(v, 2),
    badness: (v) => v,
    shape: 'place',
    over: { edge: 300 },
    list: { title: 'runs with a ping out of place', bad: 'Pings', worst: 'Farthest', worstFormat: (v) => (v === null ? '–' : ft(Math.round(v))) },
  },
} satisfies Record<string, Measure>

export type MeasureId = keyof typeof measures
export const measureIds = Object.keys(measures) as MeasureId[]
export const measureOf = (id: MeasureId): Measure => measures[id]

/** The measures as they are picked, with the finer cuts of one shown once it is picked. */
export const groups: { title: string; ids: MeasureId[] }[] = [
  { title: 'Labels', ids: ['no_label', 'bracket_120', 'bracket_600', 'withdrawn', 'pattern_gap'] },
  { title: 'Delays', ids: ['delay_far', 'delay_median'] },
  { title: 'Trips', ids: ['no_trip', 'missing'] },
  { title: 'Pings', ids: ['pings', 'silence', 'dropped', 'place'] },
]

const cutsOf: Partial<Record<MeasureId, MeasureId[]>> = {
  missing: ['missing', 'missing_heard', 'missing_silent', 'missing_maybe'],
  dropped: ['dropped', 'dropped_backward', 'dropped_too_fast', 'dropped_stale', 'dropped_off_start', 'dropped_no_pattern', 'dropped_before_start'],
}

/** The entry a measure is under, and its cuts, itself first. */
export function family(id: MeasureId): { parent: MeasureId; cuts: MeasureId[] } {
  for (const [parent, cuts] of Object.entries(cutsOf)) if (cuts.includes(id)) return { parent: parent as MeasureId, cuts }
  return { parent: id, cuts: [] }
}

export const colorOf = ({ scale }: Measure, value: number): string => scale.colors[scale.breaks.filter((b) => value > b).length]!

/** `bad` of `of`, as in `214 of 1,020 stops`. */
export function counted(id: MeasureId, { bad, of }: Pick<Figure, 'bad' | 'of'>): string {
  const { unit } = measureOf(id)
  if (id === 'pings') return `${formatCompact(bad)} pings, ${formatCompact(of === null ? null : Math.round(of))} normal`
  if (id === 'delay_median') return `${formatNumber(bad)} of ${formatNumber(of)} over 15 min off`
  return unit ? `${formatNumber(bad)} of ${formatNumber(of)} ${unit}` : `${formatDuration(bad)} of ${formatDuration(of)}`
}

const middle = (values: number[]) => {
  const sorted = values.toSorted((a, b) => a - b)
  const half = sorted.length / 2
  return sorted.length % 2 ? sorted[Math.floor(half)]! : (sorted[half - 1]! + sorted[half]!) / 2
}

export type Against = { value: number | null; others: number[]; usual: number | null; stands: boolean }

/** A day's figure against the other days of its kind. It `stands` out when it is worse than all of them, by half or more. */
export function against(overview: Overview, id: MeasureId, day: string): Against {
  const kind = overview.days.find((d) => d.day === day)?.kind
  const alike = new Set(overview.days.filter((d) => d.kind === kind && d.day !== day).map((d) => d.day))
  const mine = overview.figures.filter((f) => f.measure === id && f.value !== null)
  const value = mine.find((f) => f.day === day)?.value ?? null
  const others = mine.filter((f) => alike.has(f.day)).map((f) => f.value!)
  const { badness } = measureOf(id)
  const worst = Math.max(...others.map(badness))
  const usual = others.length ? middle(others) : null
  const stands = value !== null && usual !== null && badness(value) > worst && badness(value) >= 1.5 * badness(usual) && badness(value) > 0.001
  return { value, others, usual, stands }
}
