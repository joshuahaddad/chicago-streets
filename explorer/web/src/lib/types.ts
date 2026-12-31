import type { Verdict } from './tokens.ts'

/** Shapes of the shared endpoints in explorer/DESIGN.md. Every time is epoch milliseconds. */
export type Day = {
  day: string
  runs: number
  pings: number
  labels: number
  routes: number
  checks_ok: boolean
  exported_at: number
}

export type DayRoute = { rt: string; runs: number; pids: number[] }

/** One vehicle on one scheduled trip. */
export type RunId = { day: string; vid: string; stst: number }

/** A row of runs.parquet. `rt` is the route with most pings, of the `rts` the run reported. */
export type RunRow = {
  rt: string
  vid: string
  stst: number
  rts: string[]
  pids: number[]
  des: string | null
  tablockid: string | null
  trip_id: string | null
  feed_id: string | number | null
  first_ping: number
  last_ping: number
  pings: number
  stops_expected: number | null
  stops_labelled: number
  withdrawn: number
  max_bracket_s: number | null
  max_gap_s: number | null
  max_place_error_ft: number | null
  median_delay_s: number | null
} & { [V in Exclude<Verdict, 'kept'>]: number }

export type PatternPoint = {
  seq: number
  typ: 'S' | 'W'
  stpid: string | null
  stpnm: string | null
  lat: number
  lon: number
  pdist: number
}

export type Pattern = {
  pid: number
  /** When this version was first seen. A run may be on an older one than the newest. */
  version: number
  versions: number[]
  rtdir: string
  ln: number
  points: PatternPoint[]
}

export type RunDetails = RunRow & { day: string; rtdir: string | null; first_stop: string | null; last_stop: string | null }

export type StopDetails = {
  stpid: string
  stpnm: string
  lat: number
  lon: number
  patterns: number[]
  routes: string[]
  day: string | null
  /** This and the figures after it are null without a day. */
  labels: number | null
  median_delay_s: number | null
  long_bracket_share: number | null
}

export type PatternDetails = {
  pid: number
  version: number
  rt: string | null
  routes: string[]
  rtdir: string
  stops: number
  first_stop: string | null
  last_stop: string | null
  ln: number
  day: string | null
  /** This and the figures after it are null without a day. */
  runs: number | null
  median_run_time_s: number | null
  coverage: number | null
}

export type FlagTarget = { type: 'run' | 'stop' | 'pattern' | 'ping' | 'other'; id: string }

export type Flag = {
  id: string
  created_at: number
  kind: string
  note: string
  url: string
  target: FlagTarget
}
