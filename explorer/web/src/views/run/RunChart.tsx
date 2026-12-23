import { memo, useMemo } from 'react'
import { Plot, type PlotHit, type PlotMark, type PlotView } from '@/chart/Plot'
import { formatDelay, formatDuration, formatSpeed } from '@/lib/format'
import { formatClock } from '@/lib/time'
import { bracketColor, delayColor, speedColor, verdictStyle } from '@/lib/tokens'
import { TooltipRows } from '@/ui/Tooltip'
import { ForecastTip, chosenForecast, forecastOf, otherForecasts } from './Forecasts'
import type { Forecast } from './forecast'
import styles from './run.module.css'
import { GUTTER, highlightMarks, runMarks } from './marks'
import { type Model, type Ping, type Stop, isLabelled } from './model'

const LABEL_MARKS = ['brackets', 'labels', 'departures', 'schedule']

export type Pointed = { t: number; ping?: Ping | undefined; stop?: Stop | undefined }

const clock = (at: number | null) => (at === null ? '–' : formatClock(at, { withSeconds: true }))

export function PingTip({ ping }: { ping: Ping }) {
  const { label, color } = verdictStyle[ping.verdict]
  return (
    <>
      <TooltipRows title={clock(ping.tmstmp)} rows={[{ label, value: `${ping.pdist.toLocaleString('en-US')} ft`, color }]} />
      <p className={styles.why}>{ping.why}</p>
    </>
  )
}

export function StopTip({ stop }: { stop: Stop }) {
  if (stop.departed_at === null) return <TooltipRows title={stop.stpnm} rows={[{ label: 'at this stop', value: 'No label' }]} />
  return (
    <TooltipRows
      title={stop.stpnm}
      rows={[
        { label: isLabelled(stop) ? 'departed' : 'departed, since withdrawn', value: clock(stop.departed_at) },
        { label: 'scheduled', value: clock(stop.scheduled_at) },
        { label: 'against the schedule', value: formatDelay(stop.delay_s), color: delayColor(stop.delay_s) },
        { label: 'between the two pings', value: formatDuration(stop.bracket_s), color: bracketColor(stop.bracket_s) },
      ]}
    />
  )
}

type Props = {
  model: Model
  view: PlotView | undefined
  onView: (view: PlotView | undefined) => void
  /** The pinned ping and stop, and those pointed at in the map or table. */
  pings: (Ping | undefined)[]
  stops: (Stop | undefined)[]
  cursor: number | undefined
  onPoint: (pointed: Pointed | undefined) => void
  onPin: (pin: { ping?: Ping | undefined; stop?: Stop | undefined }) => void
  /** CTA's forecasts, which take the place of the labels' own marks. */
  forecasts: Forecast[] | undefined
  chosen: Forecast | undefined
  onChoose: (forecast: Forecast) => void
}

/** Distance along the run against time, with the speed between kept pings under it. */
export const RunChart = memo(function RunChart(props: Props) {
  const { model, view, onView, pings, stops, cursor, onPoint, onPin, forecasts, chosen, onChoose } = props
  const base = useMemo(() => runMarks(model), [model])
  const [pinnedPing, pointedPing] = pings
  const [pinnedStop, pointedStop] = stops
  const marks = useMemo(
    () => [
      ...(forecasts ? [
            ...otherForecasts(forecasts, chosen),
            ...base.filter((m) => !LABEL_MARKS.includes(m.id)),
            ...chosenForecast(forecasts, chosen),
          ] : base),
      ...highlightMarks(model, [pinnedPing, pointedPing], [pinnedStop, pointedStop]),
    ],
    [base, forecasts, chosen, model, pinnedPing, pointedPing, pinnedStop, pointedStop],
  )
  const times = useMemo<[number, number]>(() => {
    const [from, to] = model.x
    const xs = (forecasts ?? []).flatMap((f) => f.x)
    return xs.length === 0 ? model.x : [Math.min(from, ...xs) - 30, Math.max(to, ...xs) + 30]
  }, [model, forecasts])

  const fastest = Math.max(40, ...model.kept.map((p) => p.speed_mph ?? 0))
  const speeds = useMemo<PlotMark[]>(
    () => [
      {
        type: 'draw',
        id: 'speeds',
        draw: (ctx, { x, y }) => {
          for (const [i, ping] of model.kept.entries()) {
            const before = model.kept[i - 1]
            if (!before || ping.speed_mph === null) continue
            const [from, to] = [x(model.sec(before.tmstmp)), x(model.sec(ping.tmstmp))]
            ctx.fillStyle = speedColor(ping.speed_mph)
            const top = Math.min(y(ping.speed_mph), y(0) - 1)
            ctx.fillRect(from, top, Math.max(1, to - from - (to - from > 3 ? 1 : 0)), y(0) - top)
          }
        },
      },
    ],
    [model],
  )

  const things = (hit: PlotHit | null) => ({
    ping: hit?.id === 'pings' ? model.pings[hit.index] : undefined,
    stop: hit?.id === 'departures' ? model.stops[hit.index] : undefined,
  })
  const hover = (hit: PlotHit | null, at: { x: number } | null) => {
    if (!at) return onPoint(undefined)
    onPoint({ t: hit?.x ?? at.x, ...things(hit) })
  }
  const stopTicks = model.stops.flatMap((s) => (s.along === null ? [] : [{ value: s.along, label: s.stpnm }]))
  const under = cursor === undefined ? undefined : model.kept.find((p) => model.sec(p.tmstmp) >= cursor)

  return (
    <>
      <div className={styles.distance}>
        <Plot
          label="Distance along the run against time"
          zoom="xy"
          gutter={GUTTER}
          x={{ domain: times, kind: 'service-time' }}
          y={{
            domain: model.y,
            kind: 'distance',
            label: 'Stops, by distance along the run',
            ...(stopTicks.length > 0 ? { ticks: stopTicks.toSorted((a, b) => a.value - b.value) } : {}),
          }}
          marks={marks}
          view={view}
          onView={onView}
          cursor={cursor}
          onHover={hover}
          onClick={(hit) => {
            const found = hit && forecasts && forecastOf(forecasts, hit)
            if (found) onChoose(found.forecast)
            else onPin(things(hit))
          }}
          tooltip={(hit) => {
            const { ping, stop } = things(hit)
            if (ping) return <PingTip ping={ping} />
            if (stop) return <StopTip stop={stop} />
            const found = forecasts && forecastOf(forecasts, hit)
            return found && <ForecastTip {...found} />
          }}
        />
      </div>
      <div className={styles.speed}>
        <Plot
          label="Speed between kept pings against time"
          zoom="none"
          gutter={GUTTER}
          x={{ domain: times, kind: 'service-time' }}
          y={{
            domain: [0, fastest],
            label: `mph between kept pings${under ? `: ${formatSpeed(under.speed_mph)} here` : ''}`,
          }}
          marks={speeds}
          view={{ x: view?.x ?? times, y: [0, fastest] }}
          onView={() => undefined}
          cursor={cursor}
          onHover={hover}
        />
      </div>
    </>
  )
})
