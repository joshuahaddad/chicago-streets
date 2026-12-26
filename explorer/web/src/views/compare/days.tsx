import { DAY_SECONDS, HOUR, formatDay, formatServiceTime, toServiceSeconds } from '@/lib/time'
import { seriesColors } from '@/lib/tokens'
import { formatNumber } from '@/lib/format'
import css from './compare.module.css'

export type Kind = 'weekday' | 'saturday' | 'sunday'

export type CompareDay = {
  day: string
  kind: Kind
  schedule: string | null
  runs: number
  first_ping: number
  last_ping: number
  holes: { kind: 'silent' | 'unjudged'; from: number; to: number }[]
}

export const kinds: { value: Kind; label: string; color: string }[] = [
  { value: 'weekday', label: 'Weekdays', color: seriesColors[0] },
  { value: 'saturday', label: 'Saturdays', color: seriesColors[1] },
  { value: 'sunday', label: 'Sundays', color: seriesColors[2] },
]
export const kindColor = (kind: Kind) => kinds.find((k) => k.value === kind)!.color

/** The seconds of a day with no data: before the recording began, after it ended, and its holes. */
export function unrecorded({ day, first_ping, last_ping, holes }: CompareDay): { from: number; to: number; why: string }[] {
  const first = toServiceSeconds(day, first_ping)
  const last = toServiceSeconds(day, last_ping)
  return [
    ...(first > 6 * HOUR ? [{ from: 0, to: first, why: 'not recorded' }] : []),
    ...holes.map((h) => ({
      from: toServiceSeconds(day, h.from),
      to: toServiceSeconds(day, h.to),
      why: h.kind === 'silent' ? 'no pings' : 'no stored pattern',
    })),
    ...(last < DAY_SECONDS ? [{ from: last, to: 28 * HOUR, why: 'not recorded' }] : []),
  ]
}

/** What is missing from a day, in words. */
export const gapsOf = (day: CompareDay) =>
  unrecorded(day)
    .map((gap) => `${gap.why} ${formatServiceTime(gap.from)} to ${formatServiceTime(gap.to)}`)
    .join(', ')

const NEXT = 86_400_000

/** Every date from the first exported day to the last, with undefined for one that isn't there. */
export function calendar(days: CompareDay[]): { day: string; found: CompareDay | undefined }[] {
  const byDay = new Map(days.map((d) => [d.day, d]))
  const out: { day: string; found: CompareDay | undefined }[] = []
  const last = Date.parse(days.at(-1)?.day ?? '')
  for (let at = Date.parse(days[0]?.day ?? ''); at <= last; at += NEXT) {
    const day = new Date(at).toISOString().slice(0, 10)
    out.push({ day, found: byDay.get(day) })
  }
  return out
}

type Props = {
  days: CompareDay[]
  /** What this comparison has on each day. */
  counts: Map<string, number>
  unit: string
  picked: string | undefined
  onPick: (day: string | undefined) => void
}

/** The days as a row of buttons, with how much each has. Picking one sets it against the others. */
export function DayStrip({ days, counts, unit, picked, onPick }: Props) {
  return (
    <div className={css.days} role="group" aria-label="Pick a day to set against the others">
      {calendar(days).map(({ day, found }, i, all) => {
        const count = counts.get(day) ?? 0
        const gaps = found ? gapsOf(found) : ''
        const isNew = found?.schedule && all.slice(0, i).findLast((d) => d.found)?.found?.schedule !== found.schedule && i > 0
        return (
          <button
            key={day}
            type="button"
            className={css.day}
            disabled={count === 0}
            aria-pressed={picked === day}
            data-new={isNew ? true : undefined}
            title={[formatDay(day), found ? `${formatNumber(count)} ${unit}` : 'no data', gaps, isNew ? 'a new CTA schedule begins' : ''].filter(Boolean).join('. ')}
            onClick={() => onPick(picked === day ? undefined : day)}
          >
            <span>{formatDay(day).replace(/, \w+/, '')}</span>
            <b>{found ? formatNumber(count) : 'none'}</b>
            <i style={{ background: found ? kindColor(found.kind) : 'transparent' }} data-partial={gaps ? true : undefined} />
          </button>
        )
      })}
    </div>
  )
}
