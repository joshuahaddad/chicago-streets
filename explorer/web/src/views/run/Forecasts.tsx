import { ChevronLeft, ChevronRight } from 'lucide-react'
import { memo } from 'react'
import type { PlotHit, PlotMark } from '@/chart/Plot'
import { formatDuration } from '@/lib/format'
import { formatClock } from '@/lib/time'
import { ink, seriesColors, verdictStyle } from '@/lib/tokens'
import { Legend } from '@/ui/Legend'
import { TooltipRows } from '@/ui/Tooltip'
import { type Forecast, type ForecastStop, medianMiss } from './forecast'
import { halo } from './marks'
import styles from './run.module.css'

const CTA = seriesColors[2]
const clock = (epochMs: number) => formatClock(epochMs, { withSeconds: true })
/** To 5 s: a forecast is to the minute, and a departure is known to about 30 s. */
const rough = (seconds: number) => formatDuration(Math.round(seconds / 5) * 5)

/** CTA's time against what happened: `4 min 10 s too early`. */
export const missText = (seconds: number): string =>
  Math.abs(seconds) < 30 ? 'about right' : `${rough(Math.abs(seconds))} too ${seconds < 0 ? 'early' : 'late'}`

const lineOf = (forecasts: Forecast[], f: Forecast): PlotMark & { type: 'line' } => ({
  type: 'line',
  id: `ask-${forecasts.indexOf(f)}`,
  x: f.x,
  y: f.y,
  color: CTA,
})

/** Every forecast but the chosen one, faint, to go under the bus's path. */
export const otherForecasts = (forecasts: Forecast[], chosen: Forecast | undefined): PlotMark[] =>
  forecasts.filter((f) => f !== chosen).map((f) => ({ ...lineOf(forecasts, f), width: 1.5, dim: true }))

/** The chosen forecast, named at its end, to go over the bus's path, which an accurate one lies along. */
export function chosenForecast(forecasts: Forecast[], chosen: Forecast | undefined): PlotMark[] {
  const delayed = forecasts.filter((f) => f.delayed)
  const last = chosen?.stops.at(-1)
  return [
    ...(chosen ? [{ ...lineOf(forecasts, chosen), width: 3 }] : []),
    {
      type: 'points',
      id: 'asks-delayed',
      x: delayed.map((f) => f.x[0]!),
      y: delayed.map((f) => f.y[0]!),
      color: CTA,
      shape: 'ring',
      size: 9,
      hit: false,
    },
    {
      type: 'draw',
      id: 'ask-end',
      draw: (ctx, { x, y }) => {
        if (!chosen || !last) return
        const at = [x(chosen.x.at(-1)!), y(last.along)] as const
        ctx.fillStyle = CTA
        ctx.beginPath()
        ctx.arc(...at, 4.5, 0, Math.PI * 2)
        ctx.fill()
        if (last.miss_s === null) return
        const text = `Its last stop: ${missText(last.miss_s)}`
        const beside = at[0] + ctx.measureText(text).width + 24 < ctx.canvas.clientWidth
        ctx.textAlign = beside ? 'left' : 'right'
        ctx.textBaseline = 'middle'
        ctx.fillStyle = ink.text
        // Clear of the path, which climbs to the right.
        halo(ctx, text, at[0] + (beside ? 10 : -10), Math.max(16, at[1] + (beside ? 13 : -13)))
      },
    },
  ]
}

export function forecastOf(forecasts: Forecast[], hit: PlotHit): { forecast: Forecast; stop: ForecastStop | undefined } | undefined {
  const forecast = hit.id.startsWith('ask-') ? forecasts[Number(hit.id.slice(4))] : undefined
  return forecast && { forecast, stop: forecast.at[hit.index] }
}

export function ForecastTip({ forecast, stop }: { forecast: Forecast; stop: ForecastStop | undefined }) {
  if (!stop) return <TooltipRows title="The bus, when CTA made this forecast" rows={[{ label: 'asked', value: clock(forecast.made_at) }]} />
  const ahead = (stop.at - forecast.made_at) / 1000
  return (
    <TooltipRows
      title={stop.name}
      rows={[
        { label: stop.kind === 'departure' ? 'CTA’s departure' : 'CTA’s arrival', value: clock(stop.at), color: CTA },
        { label: 'what the label says', value: stop.actual === null ? 'No label' : clock(stop.actual), color: verdictStyle.kept.color },
        ...(stop.miss_s === null ? [] : [{ label: 'against the label', value: missText(stop.miss_s) }]),
        { label: `asked, ${rough(Math.max(0, ahead))} ahead`, value: clock(forecast.made_at) },
      ]}
    />
  )
}

type BarProps = { forecasts: Forecast[]; chosen: Forecast | undefined; onChoose: (forecast: Forecast) => void }

/** The chosen forecast in words, steps to the one before and after, and what the lines can't show. */
export const ForecastBar = memo(function ForecastBar({ forecasts, chosen, onChoose }: BarProps) {
  if (!chosen) return <p className={styles.forecasts}>CTA was never asked about this run.</p>
  const at = forecasts.indexOf(chosen)
  const [before, after] = [forecasts[at - 1], forecasts[at + 1]]
  const ahead = (chosen.stops.at(-1)!.at - chosen.made_at) / 60_000
  const misses = [[0, 5], [5, 15], [15, 31]].map(([from, to]) => medianMiss(forecasts, from!, to!))
  return (
    <div className={styles.forecasts}>
      <div className={styles.forecastHead}>
        <button type="button" className="icon-btn" aria-label="Forecast before" disabled={!before} onClick={() => onChoose(before!)}>
          <ChevronLeft size={16} aria-hidden />
        </button>
        <span className="num">
          Forecast {at + 1} of {forecasts.length}, asked at <strong>{clock(chosen.made_at)}</strong>
        </span>
        <button type="button" className="icon-btn" aria-label="Forecast after" disabled={!after} onClick={() => onChoose(after!)}>
          <ChevronRight size={16} aria-hidden />
        </button>
        <span>
          {chosen.stops.length} stops, up to {Math.round(ahead)} min ahead{chosen.delayed && '. CTA called the bus delayed'}
        </span>
        <span title="The median size of CTA’s miss over the whole run, by how far ahead the stop was when CTA was asked">
          Median miss by minutes ahead: 0–5 <strong>{text(misses[0])}</strong>, 5–15 <strong>{text(misses[1])}</strong>, 15–30{' '}
          <strong>{text(misses[2])}</strong>
        </span>
      </div>
      <Legend
        items={[
          { label: 'The bus', color: verdictStyle.kept.color, shape: 'line' },
          { label: 'Chosen forecast', color: CTA, shape: 'line' },
          { label: 'CTA called it delayed', color: CTA, shape: 'ring' },
        ]}
      />
      <p>
        Left of the bus’s path, CTA was too early. Right of it, too late. A line ends at 30 minutes or at the second-last stop because CTA’s
        forecast does. CTA’s times are arrivals, so a miss is against when the label has the bus arrive. Before a trip starts, its first stop’s time is usually the
        timetable’s.
      </p>
    </div>
  )
})

const text = (seconds: number | undefined) => (seconds === undefined ? '–' : rough(seconds))
