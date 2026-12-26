const whole = new Intl.NumberFormat('en-US', { maximumFractionDigits: 0 })
const compact = new Intl.NumberFormat('en-US', { notation: 'compact', maximumFractionDigits: 1 })

export const MISSING = '–'

type Maybe = number | null | undefined
const absent = (n: Maybe): n is null | undefined => n === null || n === undefined || Number.isNaN(n)

export const formatNumber = (n: Maybe): string => (absent(n) ? MISSING : whole.format(n))

/** 1,284 in full, then 12.9K and 2.1M. */
export const formatCompact = (n: Maybe): string =>
  absent(n) ? MISSING : Math.abs(n) < 10_000 ? whole.format(n) : compact.format(n)

/** A share from 0 to 1 as `5.8%`. */
export const formatPercent = (share: Maybe, digits = 1): string =>
  absent(share) ? MISSING : `${(share * 100).toFixed(digits)}%`

/** Feet, in miles from a tenth of a mile up. */
export const formatDistance = (feet: Maybe): string =>
  absent(feet) ? MISSING : Math.abs(feet) < 528 ? `${whole.format(feet)} ft` : `${(feet / 5280).toFixed(2)} mi`

export const formatSpeed = (mph: Maybe): string => (absent(mph) ? MISSING : `${Math.round(mph)} mph`)

/** Seconds as `45 s`, `3 min 20 s` or `1 h 12 min`. */
export function formatDuration(seconds: Maybe): string {
  if (absent(seconds)) return MISSING
  const sign = seconds < 0 ? '−' : ''
  const s = Math.round(Math.abs(seconds))
  if (s < 60) return `${sign}${s} s`
  if (s < 3600) return `${sign}${Math.floor(s / 60)} min${s % 60 ? ` ${s % 60} s` : ''}`
  const minutes = Math.round((s % 3600) / 60)
  return minutes === 60 ? `${sign}${Math.floor(s / 3600) + 1} h` : `${sign}${Math.floor(s / 3600)} h${minutes ? ` ${minutes} min` : ''}`
}

/** A delay in seconds as words: `2 min late`, `40 s early`, `on time` under 30 s. */
export function formatDelay(seconds: Maybe): string {
  if (absent(seconds)) return MISSING
  if (Math.abs(seconds) < 30) return 'on time'
  const size = Math.abs(seconds) < 60 ? `${Math.round(Math.abs(seconds))} s` : `${Math.round(Math.abs(seconds) / 60)} min`
  return `${size} ${seconds > 0 ? 'late' : 'early'}`
}
