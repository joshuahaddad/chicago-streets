export const TIME_ZONE = 'America/Chicago'
export const HOUR = 3600
export const DAY_SECONDS = 24 * HOUR

const offsetFormat = new Intl.DateTimeFormat('en-US', {
  timeZone: TIME_ZONE,
  hourCycle: 'h23',
  year: 'numeric',
  month: 'numeric',
  day: 'numeric',
  hour: 'numeric',
  minute: 'numeric',
  second: 'numeric',
})

function chicagoOffsetMs(epochMs: number): number {
  const part: Record<string, number> = {}
  for (const { type, value } of offsetFormat.formatToParts(epochMs)) part[type] = Number(value)
  const wall = Date.UTC(part.year!, part.month! - 1, part.day!, part.hour!, part.minute!, part.second!)
  return wall - Math.floor(epochMs / 1000) * 1000
}

const starts = new Map<string, number>()

/**
 * Epoch ms of a service day's second 0. GTFS counts from noon less 12 hours, which is midnight
 * except on the two days a year the clocks change.
 */
export function serviceDayStart(day: string): number {
  const known = starts.get(day)
  if (known !== undefined) return known
  const noonAsUtc = Date.parse(`${day}T12:00:00Z`)
  if (Number.isNaN(noonAsUtc)) throw new Error(`Not a service day: ${day}`)
  const start = noonAsUtc - chicagoOffsetMs(noonAsUtc) - (DAY_SECONDS / 2) * 1000
  starts.set(day, start)
  return start
}

/** Epoch ms to seconds of the service day. Passes 86,400 after midnight. */
export const toServiceSeconds = (day: string, epochMs: number): number => (epochMs - serviceDayStart(day)) / 1000

/** Seconds of the service day to epoch ms. */
export const fromServiceSeconds = (day: string, seconds: number): number => serviceDayStart(day) + seconds * 1000

const two = (n: number) => String(n).padStart(2, '0')

/** Service seconds as a clock: `07:05`, and `00:34 +1` for 24:34. */
export function formatServiceTime(seconds: number, { withSeconds = false } = {}): string {
  const total = withSeconds ? Math.floor(seconds) : Math.floor(seconds / 60) * 60
  const days = Math.floor(total / DAY_SECONDS)
  const rest = total - days * DAY_SECONDS
  const clock = `${two(Math.floor(rest / HOUR))}:${two(Math.floor((rest % HOUR) / 60))}`
  const suffix = days === 0 ? '' : days > 0 ? ` +${days}` : ` −${-days}`
  return `${clock}${withSeconds ? `:${two(rest % 60)}` : ''}${suffix}`
}

const clockFormat = new Intl.DateTimeFormat('en-GB', { timeZone: TIME_ZONE, hour: '2-digit', minute: '2-digit' })
const clockSecondsFormat = new Intl.DateTimeFormat('en-GB', {
  timeZone: TIME_ZONE,
  hour: '2-digit',
  minute: '2-digit',
  second: '2-digit',
})
const dateTimeFormat = new Intl.DateTimeFormat('en-US', {
  timeZone: TIME_ZONE,
  month: 'short',
  day: 'numeric',
  hour: '2-digit',
  minute: '2-digit',
  hourCycle: 'h23',
})

/** Epoch ms as a Chicago clock: `18:58`, or `18:58:30`. */
export const formatClock = (epochMs: number, { withSeconds = false } = {}): string =>
  (withSeconds ? clockSecondsFormat : clockFormat).format(epochMs)

/** Epoch ms as `Dec 17, 18:58` in Chicago. */
export const formatDateTime = (epochMs: number): string => dateTimeFormat.format(epochMs)

const dayFormat = new Intl.DateTimeFormat('en-US', { timeZone: 'UTC', weekday: 'short', month: 'short', day: 'numeric' })

/** `2026-12-17` as `Thu, Dec 17`. */
export const formatDay = (day: string): string => dayFormat.format(Date.parse(`${day}T00:00:00Z`))

const TIME_STEPS = [1, 5, 10, 30, 60, 120, 300, 600, 900, 1800, HOUR, 2 * HOUR, 3 * HOUR, 6 * HOUR, 12 * HOUR, DAY_SECONDS]

/** Round clock times inside a domain of service seconds, about `count` of them. */
export function timeTicks([from, to]: readonly [number, number], count: number): number[] {
  const step = TIME_STEPS.find((s) => (to - from) / s <= count) ?? DAY_SECONDS
  const ticks: number[] = []
  for (let t = Math.ceil(from / step) * step; t <= to; t += step) ticks.push(t)
  return ticks
}
