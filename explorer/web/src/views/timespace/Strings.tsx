import { useMemo } from 'react'
import { Plot, type PlotHit, type PlotMark, type PlotView } from '@/chart/Plot'
import type { Table } from '@/lib/arrow'
import { formatDelay, formatDistance, formatDuration, formatNumber, formatSpeed } from '@/lib/format'
import { parseRunId } from '@/lib/links'
import { defineParams, p } from '@/lib/params'
import { pingFacts } from '@/lib/ping'
import { type Domain, extent } from '@/lib/scale'
import { select, useSelection } from '@/lib/selection'
import { formatServiceTime, fromServiceSeconds, toServiceSeconds } from '@/lib/time'
import { VERDICTS, type Verdict, delayColor, delaySteps, ink, speedColor, speedSteps, verdictOf, verdictStyle } from '@/lib/tokens'
import { useUrlState } from '@/lib/useUrlState'
import { Combobox } from '@/ui/Combobox'
import { PingCard } from '@/ui/DataCard'
import { Legend } from '@/ui/Legend'
import { TooltipRows } from '@/ui/Tooltip'
import { View } from '@/ui/View'
import { Checkbox, Segmented } from '@/ui/controls'
import { Headway } from './Headway'
import { BUNCHED_COLOR, GAP_COLOR, GUTTER, wash } from './look'
import {
  type Due,
  type Hole,
  type Line,
  type PatternInfo,
  averageWait,
  isBunched,
  isLongGap,
  readDepartures,
  readPings,
  readTimetable,
  sharedLines,
  speedAlong,
  waitsByStop,
} from './model'
import css from './timespace.module.css'

const params = defineParams({
  color: p.oneOf(['speed', 'delay'], 'speed'),
  timetable: p.bool(),
  dropped: p.bool(),
  shared: p.bool(true),
  /** The stop whose waits are shown, as its stpid. */
  at: p.str(),
  x: p.range(),
})

const HOUR = 3600
const SPANS = [
  { value: 'day', label: 'All day', x: undefined },
  { value: 'am', label: '6–10', x: [6 * HOUR, 10 * HOUR] },
  { value: 'mid', label: '10–15', x: [10 * HOUR, 15 * HOUR] },
  { value: 'pm', label: '15–19', x: [15 * HOUR, 19 * HOUR] },
  { value: 'late', label: '19–24', x: [19 * HOUR, 24 * HOUR] },
] as const

/** The dues of one trip, in the order it passes the stops. */
function tripsOf(timetable: Due[]): Due[][] {
  const trips = new Map<string, Due[]>()
  for (const due of timetable) {
    const known = trips.get(due.key)
    if (known) known.push(due)
    else trips.set(due.key, [due])
  }
  return [...trips.values()]
}

type Props = { day: string; info: PatternInfo; pings: Table; departures: Table; timetable: Table; holes: Hole[] }

export function Strings({ day, info, pings: pingTable, departures: departureTable, timetable: dueTable, holes: feedHoles }: Props) {
  const [state, set] = useUrlState(params)
  const selection = useSelection()
  const { stops, ln, pid } = info

  const { lines, dropped, jumps } = useMemo(() => readPings(pingTable, day), [pingTable, day])
  const departures = useMemo(() => readDepartures(departureTable, day), [departureTable, day])
  const timetable = useMemo(() => readTimetable(dueTable), [dueTable])
  const others = useMemo(() => sharedLines(departures, stops, pid), [departures, stops, pid])
  const holes = useMemo(
    () => feedHoles.map((h) => ({ ...h, from: toServiceSeconds(day, h.from), to: toServiceSeconds(day, h.to) })),
    [feedHoles, day],
  )
  const waits = useMemo(() => waitsByStop(departures, timetable, holes, stops.length), [departures, timetable, holes, stops])

  const domain = useMemo<Domain>(() => {
    const [from, to] = extent(...lines.map((line) => line.t)) ?? [0, 24 * HOUR]
    return [Math.floor(from / 1800) * 1800, Math.ceil(to / 1800) * 1800]
  }, [lines])
  const x = state.x ?? domain
  const view = useMemo<PlotView | undefined>(() => state.x && { x: state.x, y: [0, ln] }, [state.x, ln])
  const onView = (next: PlotView | undefined) => set({ x: next?.x }, { replace: true })

  const picked = state.at ?? (selection?.type === 'stop' ? selection.stpid : undefined)
  const found = stops.findIndex((stop) => stop.stpid === picked)
  const place = found >= 0 ? found : Math.floor(stops.length / 2)
  const chosenRun = selection?.type === 'run' && selection.day === day ? `${selection.vid}/${selection.stst}` : undefined

  const openRun = (id: string) => {
    const run = parseRunId(`${day}/${id}`)
    if (run) select({ type: 'run', ...run })
  }
  const pickStop = (feet: number) => {
    const nearest = stops.reduce((best, stop) => (Math.abs(stop.pdist - feet) < Math.abs(best.pdist - feet) ? stop : best))
    set({ at: nearest.stpid })
  }

  const trips = useMemo(() => tripsOf(timetable), [timetable])
  const missing = useMemo(() => trips.filter((trip) => trip[0]!.kind !== 'run'), [trips])
  const byId = useMemo(() => new Map([...lines, ...others].map((line) => [line.id, line])), [lines, others])

  const marks = useMemo<PlotMark[]>(() => {
    const drawn: PlotMark[] = []
    const width = x[1] - x[0] > 8 * HOUR ? 1.25 : 2
    const colorOf = (line: Line) => (i: number) => (state.color === 'speed' ? speedColor(line.speed[i]) : delayColor(line.delay[i]))
    for (const hole of holes) {
      drawn.push({
        type: 'band',
        id: `hole ${hole.from}`,
        axis: 'x',
        from: hole.from,
        to: hole.to,
        color: ink.muted,
        label: hole.kind === 'silent' ? 'no pings' : 'no stored pattern',
      })
    }
    drawn.push({
      type: 'draw',
      id: 'gaps',
      draw: (ctx, scale) => {
        ctx.fillStyle = wash(GAP_COLOR, 0.13)
        waits.forEach((stop, i) => {
          const below = i > 0 ? (stops[i]!.pdist + stops[i - 1]!.pdist) / 2 : 0
          const above = i + 1 < stops.length ? (stops[i]!.pdist + stops[i + 1]!.pdist) / 2 : ln
          for (const wait of stop.waits) {
            if (isLongGap(wait)) ctx.fillRect(scale.x(wait.from), scale.y(above), scale.x(wait.to) - scale.x(wait.from), scale.y(below) - scale.y(above))
          }
        })
      },
    })
    if (state.timetable) {
      drawn.push({
        type: 'draw',
        id: 'timetable',
        draw: (ctx, scale) => {
          for (const trip of trips) {
            const { kind } = trip[0]!
            ctx.strokeStyle = kind === 'run' ? ink.axis : ink.muted
            ctx.lineWidth = kind === 'run' ? 1 : 1.5
            ctx.setLineDash(kind === 'run' ? [] : kind === 'missing' ? [7, 4] : [2, 4])
            ctx.beginPath()
            for (const due of trip) ctx.lineTo(scale.x(due.t), scale.y(stops[due.place]!.pdist))
            ctx.stroke()
          }
        },
      })
    }
    drawn.push({
      type: 'points',
      id: 'bunched',
      x: waits.flatMap((stop) => stop.waits.filter(isBunched).map((wait) => (wait.from + wait.to) / 2)),
      y: waits.flatMap((stop, i) => stop.waits.filter(isBunched).map(() => stops[i]!.pdist)),
      color: wash(BUNCHED_COLOR, 0.45),
      size: 5.9,
      hit: false,
    })
    drawn.push({
      type: 'draw',
      id: 'silences',
      draw: (ctx, scale) => {
        ctx.strokeStyle = ink.muted
        ctx.lineWidth = 1
        ctx.setLineDash([1, 4])
        ctx.beginPath()
        for (const line of state.shared ? [...lines, ...others] : lines) {
          for (const [t0, feet0, t1, feet1] of line.silences) {
            ctx.moveTo(scale.x(t0), scale.y(feet0))
            ctx.lineTo(scale.x(t1), scale.y(feet1))
          }
        }
        ctx.stroke()
      },
    })
    const chosen = chosenRun ? byId.get(chosenRun) : undefined
    if (chosen) drawn.push({ type: 'line', id: 'halo', x: chosen.t, y: chosen.feet, color: ink.selected, width: 7, hit: false })
    if (state.shared) {
      for (const line of others) drawn.push({ type: 'line', id: line.id, x: line.t, y: line.feet, color: colorOf(line), width: width / 2 })
    }
    for (const line of lines) drawn.push({ type: 'line', id: line.id, x: line.t, y: line.feet, color: colorOf(line), width })
    if (chosen) drawn.push({ type: 'line', id: chosen.id, x: chosen.t, y: chosen.feet, color: colorOf(chosen), width: 3 })
    if (state.dropped) {
      drawn.push({
        type: 'draw',
        id: 'jumps',
        draw: (ctx, scale) => {
          ctx.strokeStyle = ink.muted
          ctx.globalAlpha = 0.6
          ctx.beginPath()
          for (const [t0, feet0, t1, feet1] of jumps) {
            ctx.moveTo(scale.x(t0), scale.y(feet0))
            ctx.lineTo(scale.x(t1), scale.y(feet1))
          }
          ctx.stroke()
        },
      })
      drawn.push({
        type: 'points',
        id: 'dropped',
        x: dropped.map((d) => d.t),
        y: dropped.map((d) => d.feet),
        color: (i) => verdictOf(dropped[i]!.verdict).color,
        shape: (i) => verdictOf(dropped[i]!.verdict).shape,
        size: 7,
      })
    }
    if (state.timetable) {
      drawn.push({
        type: 'points',
        id: 'missing',
        x: missing.map((trip) => trip[0]!.t),
        y: missing.map((trip) => stops[trip[0]!.place]!.pdist),
        color: ink.muted,
        shape: (i) => (missing[i]![0]!.kind === 'missing' ? 'cross' : 'ring'),
        size: 9,
      })
    }
    drawn.push({
      type: 'draw',
      id: 'stops',
      draw: (ctx, scale) => {
        ctx.strokeStyle = ink.muted
        ctx.lineWidth = 1
        ctx.beginPath()
        for (const stop of stops) {
          ctx.moveTo(GUTTER, scale.y(stop.pdist))
          ctx.lineTo(GUTTER + 4, scale.y(stop.pdist))
        }
        ctx.stroke()
      },
    })
    drawn.push({ type: 'rule', id: 'picked', axis: 'y', at: stops[place]!.pdist, label: stops[place]!.stpnm })
    return drawn
  }, [state, holes, waits, trips, missing, lines, others, byId, chosenRun, dropped, jumps, stops, ln, place, x])

  const speeds = useMemo(() => speedAlong(lines, ln, x), [lines, ln, x])
  const speedMarks = useMemo<PlotMark[]>(
    () => [
      {
        type: 'draw',
        id: 'bars',
        draw: (ctx, scale) => {
          for (const bin of speeds) {
            if (Number.isNaN(bin.mph)) continue
            ctx.fillStyle = speedColor(bin.mph)
            ctx.fillRect(scale.x(0), scale.y(bin.to) + 0.5, scale.x(bin.mph) - scale.x(0), scale.y(bin.from) - scale.y(bin.to) - 1)
          }
        },
      },
      { type: 'points', id: 'speed', x: speeds.map((b) => b.mph), y: speeds.map((b) => (b.from + b.to) / 2), color: 'transparent', size: 1 },
    ],
    [speeds],
  )

  /** The card of a run's ping. The last kept one before it is on the run's line. */
  const cardOf = (run: string, { t, ...ping }: { t: number; pdist: number; verdict: Verdict; speed_mph: number | null }) => {
    const line = lines.find(({ id }) => id === run)
    const last = line?.t.findLastIndex((before) => before < t) ?? -1
    const kept = last < 0 ? undefined : { at: fromServiceSeconds(day, line!.t[last]!), pid, pdist: line!.feet[last]! }
    return <PingCard title={nameOf(run)} ping={pingFacts({ ...ping, pid, at: fromServiceSeconds(day, t) }, kept)} />
  }

  const tooltip = ({ id, index, x: at, y: feet }: PlotHit) => {
    if (id === 'missing') {
      const due = missing[index]![0]!
      return (
        <>
          <TooltipRows title={`Trip due out at ${formatServiceTime(due.stst)}`} rows={[]} />
          <p className={css.note}>
            {due.kind === 'maybe'
              ? 'No run was matched to it, but one without a trip starts when it would.'
              : due.routePings === 0
                ? 'No run was matched to it. Nothing at all was heard from the route meanwhile, so that says nothing about the trip.'
                : `No run was matched to it, though the route’s other buses sent ${formatNumber(due.routePings)} pings meanwhile. That doesn’t prove it was cancelled.`}
          </p>
        </>
      )
    }
    if (id === 'dropped') {
      const { id: run, t, feet: pdist, verdict } = dropped[index]!
      return cardOf(run, { t, pdist, verdict, speed_mph: null })
    }
    const own = lines.find((line) => line.id === id)
    if (own) return cardOf(id, { t: at, pdist: feet, verdict: 'kept', speed_mph: own.speed[index]! })
    const line = byId.get(id)
    if (!line) return null
    return (
      <TooltipRows
        title={nameOf(id)}
        rows={[
          { label: 'clock', value: formatServiceTime(at, { withSeconds: true }) },
          { label: 'along the pattern', value: formatDistance(feet) },
          { label: 'speed', value: formatSpeed(line.speed[index]) },
          { label: 'against schedule', value: formatDelay(line.delay[index]) },
        ]}
      />
    )
  }

  const counts = useMemo(() => {
    const seen: Partial<Record<Verdict, number>> = {}
    for (const { verdict } of dropped) seen[verdict as Verdict] = (seen[verdict as Verdict] ?? 0) + 1
    return seen
  }, [dropped])
  const inView = waits[place]!.waits.filter((w) => w.from >= x[0] && w.to <= x[1] && !w.inHole && w.unseen === 0)
  const actual = averageWait(inView.map((w) => w.to - w.from))
  const span = SPANS.find((s) => s.x?.[0] === state.x?.[0] && s.x?.[1] === state.x?.[1])
  const steps = state.color === 'speed' ? speedSteps : delaySteps

  return (
    <View
      toolbar={
        <>
          <Segmented
            label="Hours"
            options={SPANS}
            value={(span?.value ?? '') as 'day'}
            onChange={(value) => set({ x: SPANS.find((s) => s.value === value)?.x })}
          />
          <Segmented
            label="Colour by"
            options={[
              { value: 'speed', label: 'Speed' },
              { value: 'delay', label: 'Delay' },
            ]}
            value={state.color}
            onChange={(color) => set({ color })}
          />
          <Checkbox
            label={`Timetable${missing.length ? ` (${missing.length} with no run)` : ''}`}
            checked={state.timetable}
            onChange={(on) => set({ timetable: on })}
          />
          <Checkbox label={`Pings not kept (${formatNumber(dropped.length)})`} checked={state.dropped} onChange={(on) => set({ dropped: on })} />
          {others.length > 0 && (
            <Checkbox label={`Other patterns (${others.length})`} checked={state.shared} onChange={(on) => set({ shared: on })} />
          )}
          <Combobox
            label="Waits at"
            placeholder="Pick a stop"
            value={stops[place]!.stpid}
            options={stops.map((stop) => ({ value: stop.stpid, label: stop.stpnm, note: formatDistance(stop.pdist) }))}
            onChange={(next) => set({ at: next })}
          />
        </>
      }
    >
      <div className={css.frame}>
        <div className={css.legend}>
          <Legend
            items={[
              ...steps.map((step) => ({ ...step, shape: 'line' as const })),
              { label: 'within 60 s of the bus ahead', color: wash(BUNCHED_COLOR, 0.6), shape: 'circle' },
              { label: 'gap over 15 min and twice the timetable’s', color: wash(GAP_COLOR, 0.25), shape: 'square' },
              ...(state.timetable && missing.length ? [{ label: 'scheduled, no run', color: ink.muted, shape: 'cross' as const }] : []),
              ...(state.dropped ? VERDICTS.filter((v) => counts[v]).map((v) => ({ ...verdictStyle[v], count: counts[v]! })) : []),
            ]}
          />
        </div>
        <Plot
          label={`Distance against time for ${lines.length} runs on pattern ${pid}`}
          gutter={GUTTER}
          x={{ domain, kind: 'service-time' }}
          y={{ domain: [0, ln], label: `${lines.length} runs, ${info.rtdir.toLowerCase()} up the page. Only route ${info.rt} is shown`, ticks: stops.map((s) => ({ value: s.pdist, label: s.stpnm })) }}
          marks={marks}
          view={view}
          onView={onView}
          tooltip={tooltip}
          onClick={(hit, at) => (hit && hit.id !== 'missing' ? openRun(hit.id === 'dropped' ? dropped[hit.index]!.id : hit.id) : pickStop(at.y))}
        />
        <Plot
          label="Speed along the pattern"
          gutter={6}
          zoom="none"
          x={{ domain: [0, Math.max(20, ...speeds.map((b) => (Number.isNaN(b.mph) ? 0 : b.mph)))], label: 'average mph' }}
          y={{ domain: [0, ln], ticks: [] }}
          marks={speedMarks}
          tooltip={({ index }) => {
            const bin = speeds[index]!
            return (
              <TooltipRows
                title={`${formatDistance(bin.from)} to ${formatDistance(bin.to)}`}
                rows={[
                  { label: 'on average', value: `${bin.mph.toFixed(1)} mph` },
                  { label: 'runs behind it', value: formatNumber(bin.runs) },
                ]}
              />
            )
          }}
        />
        <Headway stop={waits[place]!} name={stops[place]!.stpnm} domain={domain} view={x} onView={onView} chosenRun={chosenRun} onRun={openRun} holes={holes} />
        <WaitFigures actual={actual} waits={waits[place]!} x={x} />
      </div>
    </View>
  )
}

const nameOf = (id: string) => {
  const [vid, stst] = id.split('/')
  return `Bus ${vid}, the ${formatServiceTime(Number(stst))}`
}

function WaitFigures({ actual, waits, x }: { actual: number; waits: { due: number[]; waits: { from: number; to: number; unseen: number; inHole: boolean }[] }; x: Domain }) {
  const { due } = waits
  const scheduled = averageWait(due.slice(1).map((t, i) => t - due[i]!).filter((_, i) => due[i]! >= x[0] && due[i + 1]! <= x[1]))
  return (
    <dl className={css.figures}>
      <div>
        <dt>Average wait, turning up at random</dt>
        <dd>{formatDuration(actual)}</dd>
      </div>
      <div>
        <dt>If every bus kept to the timetable</dt>
        <dd>{formatDuration(scheduled)}</dd>
      </div>
    </dl>
  )
}
