import { type ReactNode, useMemo } from 'react'
import { Plot, type PlotMark } from '@/chart/Plot'
import { json } from '@/lib/api'
import { formatDelay, formatDuration, formatNumber } from '@/lib/format'
import { select, useSelection } from '@/lib/selection'
import { HOUR, formatClock, formatDay, formatServiceTime, toServiceSeconds } from '@/lib/time'
import { heatRamp, ink, seriesColors, verdictStyle } from '@/lib/tokens'
import { useApi } from '@/lib/useApi'
import { useUrlState } from '@/lib/useUrlState'
import { ErrorState, Loading } from '@/ui/Async'
import { ChartCard } from '@/ui/Card'
import { Combobox } from '@/ui/Combobox'
import { Legend } from '@/ui/Legend'
import { TooltipRows } from '@/ui/Tooltip'
import { View } from '@/ui/View'
import { lanesOf } from './bus'
import { type CompareDay, DayStrip, calendar, unrecorded } from './days'
import { params } from './params'
import css from './compare.module.css'

type BusRow = { vid: string; days: number; runs: number; routes: number; overlaps: number; longest_overlap_s: number | null }
type BusRun = {
  day: string
  rt: string
  stst: number
  pids: number[]
  des: string | null
  tablockid: string | null
  trip_id: string | null
  first_ping: number
  last_ping: number
  pings: number
  stops_expected: number | null
  stops_labelled: number
  median_delay_s: number | null
}
type Bus = {
  vid: string
  runs: BusRun[]
  silences: { day: string; stst: number; from: number; to: number }[]
  jumps: { day: string; stst: number; from_stst: number; at: number; mph: number }[]
}

const OVERLAP = seriesColors[2]
const plural = (n: number, one: string) => `${formatNumber(n)} ${one}${n === 1 ? '' : 's'}`

export function BusMode({ days, modes }: { days: CompareDay[]; modes: ReactNode }) {
  const [state, set] = useUrlState(params)
  const selection = useSelection()
  const buses = useApi(json<BusRow[]>('/api/compare/buses'))
  const vid = state.bus ?? (selection?.type === 'run' ? selection.vid : buses.data?.[0]?.vid)
  const bus = useApi(vid ? json<Bus>(`/api/compare/bus/${encodeURIComponent(vid)}`) : null)
  const options = useMemo(
    () =>
      (buses.data ?? []).map((b) => ({
        value: b.vid,
        label: b.vid,
        note: b.overlaps ? plural(b.overlaps, 'overlap') : plural(b.runs, 'run'),
      })),
    [buses.data],
  )
  const toolbar = (
    <>
      {modes}
      <Combobox label="Bus" placeholder="Pick a bus" value={vid} options={options} onChange={(next) => set({ bus: next })} />
    </>
  )
  const failed = [buses, bus].find((r) => r.error)
  if (failed) return <View toolbar={toolbar}><ErrorState error={failed.error!} onRetry={failed.reload} /></View>
  if (!buses.data || !bus.data) return <View toolbar={toolbar}><Loading label="Loading the bus" /></View>
  return <Gantt days={days} toolbar={toolbar} bus={bus.data} fleet={buses.data} />
}

function Gantt({ days, toolbar, bus, fleet }: { days: CompareDay[]; toolbar: ReactNode; bus: Bus; fleet: BusRow[] }) {
  const [state, set] = useUrlState(params)
  const selection = useSelection()
  const dates = useMemo(() => calendar(days), [days])
  const counts = useMemo(() => {
    const out = new Map<string, number>()
    for (const run of bus.runs) out.set(run.day, (out.get(run.day) ?? 0) + 1)
    return out
  }, [bus])
  const bars = useMemo(() => {
    const rowOf = new Map(dates.map((d, i) => [d.day, i]))
    const lanes = lanesOf(bus.runs.map((r) => ({ day: r.day, from: r.first_ping, to: r.last_ping })))
    return bus.runs.map((run, i) => ({
      run,
      row: rowOf.get(run.day)!,
      from: toServiceSeconds(run.day, run.first_ping),
      to: toServiceSeconds(run.day, run.last_ping),
      ...lanes[i]!,
    }))
  }, [bus, dates])
  const height = 30
  const chosen = selection?.type === 'run' && selection.vid === bus.vid ? selection : undefined
  const y = (row: number) => dates.length - 1 - row

  const marks = useMemo<PlotMark[]>(
    () => [
      {
        type: 'draw',
        id: 'gantt',
        draw: (ctx, scale) => {
          const up = (row: number) => dates.length - 1 - row
          const half = (scale.y(0) - scale.y(1)) / 2 - 3
          ctx.font = '11px system-ui, -apple-system, "Segoe UI", sans-serif'
          ctx.textBaseline = 'middle'
          dates.forEach(({ day, found }, row) => {
            const middle = scale.y(up(row))
            ctx.fillStyle = ink.grid
            const gaps = found ? unrecorded(found).filter((g) => g.why !== 'no stored pattern') : [{ from: 0, to: 29 * HOUR }]
            for (const gap of gaps) ctx.fillRect(scale.x(gap.from), middle - half, scale.x(gap.to) - scale.x(gap.from), 2 * half)
            if (!found || !counts.get(day)) {
              ctx.fillStyle = ink.muted
              ctx.textAlign = 'left'
              ctx.fillText(found ? 'not heard from' : 'no data that day', scale.x(3.2 * HOUR), middle)
            }
          })
          // A line through the runs of one block of work, so a bus waiting for its next trip reads as still out.
          ctx.strokeStyle = heatRamp[3]
          ctx.lineWidth = 2
          ctx.beginPath()
          bars.forEach((bar, i) => {
            const next = bars[i + 1]
            if (!next || next.row !== bar.row || next.run.tablockid !== bar.run.tablockid || !bar.run.tablockid) return
            ctx.moveTo(scale.x(bar.to), scale.y(up(bar.row)))
            ctx.lineTo(scale.x(next.from), scale.y(up(bar.row)))
          })
          ctx.stroke()
          for (const bar of bars) {
            const laneHeight = (2 * half) / bar.lanes
            const top = scale.y(up(bar.row)) - half + bar.lane * laneHeight
            const x = scale.x(bar.from)
            const width = Math.max(2, scale.x(bar.to) - x - 1)
            ctx.fillStyle = heatRamp[1]
            ctx.fillRect(x, top, width, laneHeight - 1)
            ctx.strokeStyle = bar.overlaps ? OVERLAP : heatRamp[4]
            ctx.lineWidth = bar.overlaps ? 2 : 1
            ctx.strokeRect(x + 0.5, top + 0.5, width - 1, laneHeight - 2)
            if (chosen && chosen.day === bar.run.day && chosen.stst === bar.run.stst) {
              ctx.strokeStyle = ink.selected
              ctx.lineWidth = 3
              ctx.strokeRect(x - 1, top - 1, width + 2, laneHeight + 1)
            }
          }
          ctx.fillStyle = verdictStyle.stale.color
          for (const gap of bus.silences) {
            const bar = bars.find((b) => b.run.day === gap.day && b.run.stst === gap.stst)
            if (!bar) continue
            const laneHeight = (2 * half) / bar.lanes
            const top = scale.y(up(bar.row)) - half + bar.lane * laneHeight
            const x = scale.x(toServiceSeconds(gap.day, gap.from))
            ctx.globalAlpha = 0.35
            ctx.fillRect(x, top + laneHeight * 0.3, scale.x(toServiceSeconds(gap.day, gap.to)) - x, laneHeight * 0.4)
            ctx.globalAlpha = 1
          }
          ctx.textAlign = 'center'
          for (const bar of bars) {
            const width = scale.x(bar.to) - scale.x(bar.from)
            if (bar.lanes > 2 || width < ctx.measureText(bar.run.rt).width + 6) continue
            const laneHeight = (2 * half) / bar.lanes
            ctx.fillStyle = ink.text
            ctx.fillText(bar.run.rt, scale.x((bar.from + bar.to) / 2), scale.y(up(bar.row)) - half + (bar.lane + 0.5) * laneHeight)
          }
        },
      },
      {
        type: 'points',
        id: 'runs',
        x: bars.flatMap((b) => [b.from, (b.from + b.to) / 2, b.to]),
        y: bars.flatMap((b) => Array(3).fill(dates.length - 1 - b.row + 0.4 - (0.8 * (b.lane + 0.5)) / b.lanes) as number[]),
        color: 'transparent',
        size: 1,
      },
    ],
    [bars, bus, chosen, counts, dates],
  )
  const over = bars.filter((b) => b.overlaps)
  const pairs = fleet.find((b) => b.vid === bus.vid)?.overlaps ?? 0
  const withAny = fleet.filter((b) => b.overlaps > 0).length

  return (
    <View
      layout="scroll"
      toolbar={
        <>
          {toolbar}
          <DayStrip days={days} counts={counts} unit="runs" picked={state.d} onPick={(d) => set({ d })} />
        </>
      }
    >
      <p className={css.lead}>
        <b>Bus {bus.vid}</b>: {plural(bus.runs.length, 'run')} on {plural(counts.size, 'day')}, on route{new Set(bus.runs.map((r) => r.rt)).size === 1 ? '' : 's'}{' '}
        {[...new Set(bus.runs.map((r) => r.rt))].toSorted((a, b) => a.localeCompare(b, 'en', { numeric: true })).join(', ')}.{' '}
        {pairs > 0
          ? `${pairs === 1 ? 'One run' : `${formatNumber(pairs)} runs`} began before an earlier one had ended. `
          : 'No two of its runs overlap. '}
        {bus.jumps.length > 0
          ? `${plural(bus.jumps.length, 'time')} it went from one run to another faster than 100 mph: ${bus.jumps.map((j) => `${formatDay(j.day)} at ${formatClock(j.at)}`).slice(0, 4).join(', ')}.`
          : 'It never changed runs faster than a bus can drive.'}{' '}
        <span className="muted">
          {formatNumber(withAny)} of {formatNumber(fleet.length)} buses have an overlap.
        </span>
      </p>
      <ChartCard
        title="What it did each day"
        subtitle="A bar a run, from its first ping to its last, with its route. A line joins runs of one block of work. White is no ping at all: a garage, or a bus that wasn’t reporting."
        legend={
          <Legend
            items={[
              { label: 'run', color: heatRamp[3] },
              ...(over.length ? [{ label: 'runs that overlap', color: OVERLAP }] : []),
              { label: 'silent 10 min or more', color: verdictStyle.stale.color },
              { label: 'not recorded', color: ink.axis },
            ]}
          />
        }
      >
        <Plot
          label={`Runs of bus ${bus.vid} by day and time`}
          height={dates.length * height + 40}
          x={{ domain: [3 * HOUR, 29 * HOUR], kind: 'service-time' }}
          y={{ domain: [-0.5, dates.length - 0.5], ticks: dates.map((d, row) => ({ value: y(row), label: `${d.day === state.d ? '▸ ' : ''}${formatDay(d.day)}` })).toReversed() }}
          marks={marks}
          onClick={(hit, at) => {
            const row = dates.length - 1 - Math.round(at.y)
            const inside = bars.filter((b) => b.row === row && at.x >= b.from && at.x <= b.to)
            const lane = (b: (typeof bars)[number]) => Math.abs(y(b.row) + 0.4 - (0.8 * (b.lane + 0.5)) / b.lanes - at.y)
            const bar = inside.toSorted((a, b) => lane(a) - lane(b))[0] ?? (hit ? bars[Math.floor(hit.index / 3)] : undefined)
            if (bar) select({ type: 'run', day: bar.run.day, vid: bus.vid, stst: bar.run.stst })
          }}
          tooltip={({ index }) => {
            const { run, from, to } = bars[Math.floor(index / 3)]!
            return (
              <TooltipRows
                title={`Route ${run.rt}${run.des ? ` to ${run.des}` : ''}, the ${formatServiceTime(run.stst)}`}
                rows={[
                  { label: 'heard from', value: `${formatServiceTime(from)} to ${formatServiceTime(to)}` },
                  { label: 'pings', value: formatNumber(run.pings) },
                  { label: 'stops labelled', value: `${formatNumber(run.stops_labelled)} of ${formatNumber(run.stops_expected)}` },
                  { label: 'median delay', value: formatDelay(run.median_delay_s) },
                  { label: 'long', value: formatDuration(to - from) },
                  { label: 'block', value: run.tablockid ?? '–' },
                ]}
              />
            )
          }}
        />
      </ChartCard>
    </View>
  )
}
