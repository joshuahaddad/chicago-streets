import { type ReactNode, useMemo } from 'react'
import { Heatmap } from '@/chart/Heatmap'
import { Plot, type PlotMark } from '@/chart/Plot'
import { arrow, json } from '@/lib/api'
import { type Table, numbers, strings } from '@/lib/arrow'
import { formatDistance, formatDuration, formatNumber } from '@/lib/format'
import { select, useSelection } from '@/lib/selection'
import { HOUR, formatDay, formatServiceTime, toServiceSeconds } from '@/lib/time'
import { heatRamp, ink, delaySteps } from '@/lib/tokens'
import { useApi } from '@/lib/useApi'
import { useUrlState } from '@/lib/useUrlState'
import { ErrorState, Loading } from '@/ui/Async'
import { ChartCard } from '@/ui/Card'
import { Legend } from '@/ui/Legend'
import { TooltipRows } from '@/ui/Tooltip'
import { View } from '@/ui/View'
import { Segmented } from '@/ui/controls'
import { type CompareDay, DayStrip, type Kind, gapsOf, kindColor, kinds, unrecorded } from './days'
import { params } from './params'
import { FEW, type Summary, hourOf, quantile, summariesBy, weightOf } from './stats'
import css from './compare.module.css'

export type PatternRoad = {
  rt: string
  pid: number
  rtdir: string
  ln: number
  from_place: number
  to_place: number
  cuts: number[]
  stops: { stpid: string; stpnm: string; pdist: number }[]
  patterns: { pid: number; timed: number; runs: number; first_day: string; last_day: string }[]
  runs: number
}

/** A run's time over the whole road or one segment of it. */
type Leg = { day: string; kind: Kind; vid: string; stst: number; leg: number; t: number; took: number; scheduled: number }

function readLegs(table: Table, kindOf: Map<string, Kind>): Leg[] {
  const day = strings(table, 'day')
  const vid = strings(table, 'vid')
  const stst = numbers(table, 'stst')
  const left = numbers(table, 'left')
  const took = numbers(table, 'took_s')
  const leg = table.getChild('leg') ? numbers(table, 'leg') : undefined
  const scheduled = table.getChild('scheduled_s') ? numbers(table, 'scheduled_s') : undefined
  return Array.from(day, (d, i) => ({
    day: d!,
    kind: kindOf.get(d!)!,
    vid: vid[i]!,
    stst: stst[i]!,
    leg: leg?.[i] ?? 0,
    t: toServiceSeconds(d!, left[i]!),
    took: took[i]!,
    scheduled: scheduled?.[i] ?? Number.NaN,
  }))
}

const MILE = 5280
type Step = { upTo: number; color: string; label: string }
const steps = (limits: number[], unit: string, colors: readonly string[]): Step[] =>
  colors.map((color, i) => ({
    upTo: limits[i] ?? Infinity,
    color,
    label: i === 0 ? `under ${limits[0]} ${unit}` : i === limits.length ? `over ${limits.at(-1)}` : `${limits[i - 1]}–${limits[i]}`,
  }))
const stepOf = (all: Step[], value: number) => (all.find((s) => value <= s.upTo) ?? all.at(-1)!).color

/** Minutes to cover a mile, darker the slower. 5 is 12 mph, 10 is 6 mph. */
const paceSteps = steps([4, 5, 6, 7, 8, 10, 13], 'min a mile', heatRamp)
const spreadSteps = steps([1, 1.5, 2, 3, 4, 6, 10], 'min a mile', heatRamp)
/** A day against the others: blue quicker, earth slower, as with delay. */
const againstSteps: Step[] = [
  { upTo: -2, label: 'over 2 min a mile quicker' },
  { upTo: -0.5, label: '0.5–2 quicker' },
  { upTo: 0.5, label: 'much the same' },
  { upTo: 2, label: '0.5–2 slower' },
  { upTo: 5, label: '2–5 slower' },
  { upTo: Infinity, label: 'over 5 slower' },
].map((step, i) => ({ ...step, color: delaySteps[i]!.color }))

type Props = { days: CompareDay[]; modes: ReactNode; rt: string | undefined; pid: number }

export function PatternMode({ days, modes, rt, pid }: Props) {
  const at = `/api/compare/pattern/${pid}`
  const road = useApi(json<PatternRoad>(at, { rt }))
  const runs = useApi(arrow(`${at}/runs`, { rt }))
  const legs = useApi(arrow(`${at}/legs`, { rt }))
  const failed = [road, runs, legs].find((r) => r.error)
  if (failed) return <View toolbar={modes}><ErrorState error={failed.error!} onRetry={failed.reload} /></View>
  if (!road.data || !runs.data || !legs.data) return <View toolbar={modes}><Loading label="Loading every day" /></View>
  return <Road days={days} modes={modes} road={road.data} runTable={runs.data} legTable={legs.data} />
}

function Road({ days, modes, road, runTable, legTable }: { days: CompareDay[]; modes: ReactNode; road: PatternRoad; runTable: Table; legTable: Table }) {
  const [state, set] = useUrlState(params)
  const kindOf = useMemo(() => new Map(days.map((d) => [d.day, d.kind])), [days])
  const runs = useMemo(() => readLegs(runTable, kindOf), [runTable, kindOf])
  const legs = useMemo(() => readLegs(legTable, kindOf), [legTable, kindOf])
  const { stops, cuts } = road
  const seg = state.seg !== undefined && state.seg >= 0 && state.seg < cuts.length - 1 ? state.seg : undefined
  const shown = useMemo(() => (seg === undefined ? runs : legs.filter((l) => l.leg === seg)), [runs, legs, seg])
  const [from, to] = seg === undefined ? [road.from_place, road.to_place] : [cuts[seg]!, cuts[seg + 1]!]
  const picked = days.find((d) => d.day === state.d)
  const kind = picked?.kind ?? state.kind
  const counts = useMemo(() => {
    const out = new Map<string, number>()
    for (const run of runs) out.set(run.day, (out.get(run.day) ?? 0) + 1)
    return out
  }, [runs])
  const feet = stops[to]!.pdist - stops[from]!.pdist
  const others = road.patterns.filter((p) => p.pid !== road.pid)

  return (
    <View
      layout="scroll"
      toolbar={
        <>
          {modes}
          <DayStrip days={days} counts={counts} unit="runs timed" picked={picked?.day} onPick={(d) => set({ d, ...(d ? {} : { show: 'typical' }) })} />
        </>
      }
    >
      <p className={css.lead}>
        <b>
          Route {road.rt} {road.rtdir.toLowerCase()}, {stops[road.from_place]!.stpnm} to {stops[road.to_place]!.stpnm}
        </b>{' '}
        ({formatDistance(stops[road.to_place]!.pdist - stops[road.from_place]!.pdist)} of the pattern’s {formatDistance(road.ln)}: nearly every run is timed at these two stops).{' '}
        {others.length > 0 &&
          `Buses on ${others.map((p) => `pattern ${p.pid} (${formatNumber(p.timed)} runs from ${formatDay(p.first_day)})`).join(', ')} cover the same road, so they are here too. `}
      </p>
      <TimeByHour
        shown={shown}
        kind={kind}
        picked={picked}
        title={seg === undefined ? 'Travel time by time of day' : `Travel time by time of day, ${stops[from]!.stpnm} to ${stops[to]!.stpnm}`}
        feet={feet}
        whole={seg === undefined}
        onWhole={() => set({ seg: undefined })}
      />
      <div className={css.maps}>
        <DaysByHour shown={shown} days={days} picked={picked?.day} feet={feet} onDay={(d) => set({ d: d === picked?.day ? undefined : d })} />
        <SegmentsByHour
          legs={legs}
          road={road}
          kind={kind}
          picked={picked}
          seg={seg}
          show={picked ? state.show : state.show === 'against' ? 'typical' : state.show}
          onShow={(show) => set({ show })}
          onKind={(next) => set({ kind: next, d: undefined, show: state.show === 'against' ? 'typical' : state.show })}
          onSegment={(next) => set({ seg: next === seg ? undefined : next })}
        />
      </div>
    </View>
  )
}

const DAY_HOURS = Array.from({ length: 29 }, (_, i) => i)
const legKey = (l: Leg) => `${l.leg}/${hourOf(l.t)}`
const pace = (seconds: number, feet: number) => (seconds / 60) * (MILE / feet)
const mphOf = (minutesAMile: number) => `${(60 / minutesAMile).toFixed(1)} mph`

type TimeProps = { shown: Leg[]; kind: Kind; picked: CompareDay | undefined; title: string; feet: number; whole: boolean; onWhole: () => void }

function TimeByHour({ shown, kind, picked, title, feet, whole, onWhole }: TimeProps) {
  const selection = useSelection()
  const chosen = selection?.type === 'run' ? selection : undefined
  const byHour = useMemo(() => summariesBy(shown, (l) => `${l.kind}/${hourOf(l.t)}`, (l) => l.took / 60), [shown])
  const due = useMemo(
    () => summariesBy(shown.filter((l) => !Number.isNaN(l.scheduled)), (l) => `${l.kind}/${hourOf(l.t)}`, (l) => l.scheduled / 60),
    [shown],
  )
  const ofDay = useMemo(
    () => (picked ? summariesBy(shown.filter((l) => l.day === picked.day), (l) => String(hourOf(l.t)), (l) => l.took / 60) : undefined),
    [shown, picked],
  )
  const [bottom, top] = useMemo(() => {
    const sorted = shown.map((l) => l.took / 60).toSorted((a, b) => a - b)
    return [Math.floor((sorted[0] ?? 0) * 0.95), Math.ceil(quantile(sorted, 0.995) * 1.05)]
  }, [shown])
  const over = shown.filter((l) => l.took / 60 > top).length
  const mine = useMemo(() => (picked ? shown.filter((l) => l.day === picked.day) : shown), [shown, picked])
  const rest = useMemo(() => (picked ? shown.filter((l) => l.day !== picked.day && l.kind === picked.kind) : []), [shown, picked])

  const marks = useMemo<PlotMark[]>(() => {
    const line = (id: string, of: (hour: number) => Summary | undefined, color: string, width: number): PlotMark[] => {
      const at = DAY_HOURS.map(of)
      const y = at.map((s) => (s && s.n >= FEW ? s.mid : Number.NaN))
      return [
        { type: 'line', id, x: DAY_HOURS.map((h) => (h + 0.5) * HOUR), y, color: ink.surface, width: width + 3, hit: false },
        { type: 'line', id, x: DAY_HOURS.map((h) => (h + 0.5) * HOUR), y, color, width, hit: false },
      ]
    }
    const dots = (id: string, of: Leg[], size: number, dim: boolean): PlotMark => ({
      type: 'points',
      id,
      x: of.map((l) => l.t),
      y: of.map((l) => l.took / 60),
      color: (i) => kindColor(of[i]!.kind),
      size,
      dim,
    })
    const band: PlotMark = {
      type: 'draw',
      id: 'band',
      draw: (ctx, scale) => {
        ctx.fillStyle = kindColor(kind)
        ctx.globalAlpha = 0.14
        for (const hour of DAY_HOURS) {
          const s = byHour.get(`${kind}/${hour}`)
          if (!s || s.n < FEW) continue
          const x = scale.x(hour * HOUR)
          ctx.fillRect(x, scale.y(s.high), scale.x((hour + 1) * HOUR) - x, scale.y(s.low) - scale.y(s.high))
        }
      },
    }
    const timetable: PlotMark = {
      type: 'draw',
      id: 'timetable',
      draw: (ctx, scale) => {
        ctx.strokeStyle = ink.text
        ctx.lineWidth = 1.5
        ctx.setLineDash([5, 3])
        ctx.beginPath()
        for (const hour of DAY_HOURS) {
          const s = due.get(`${kind}/${hour}`)
          if (!s || s.n < FEW) continue
          ctx.moveTo(scale.x(hour * HOUR), scale.y(s.mid))
          ctx.lineTo(scale.x((hour + 1) * HOUR), scale.y(s.mid))
        }
        ctx.stroke()
      },
    }
    const point = chosen && shown.find((l) => l.day === chosen.day && l.vid === chosen.vid && l.stst === chosen.stst)
    return [
      ...(picked ? unrecorded(picked).map((gap): PlotMark => ({ type: 'band', id: `gap ${gap.from}`, axis: 'x', from: gap.from, to: gap.to, color: ink.muted, label: gap.why })) : []),
      band,
      ...(picked ? [dots('rest', rest, 3, true)] : []),
      dots('mine', mine, picked ? 6 : 3.5, false),
      timetable,
      ...(picked ? [] : kinds.flatMap((k) => line(k.value, (h) => byHour.get(`${k.value}/${h}`), k.color, 2.5))),
      ...(picked && ofDay
        ? [...line('usual', (h) => byHour.get(`${kind}/${h}`), kindColor(kind), 2.5), ...line('day', (h) => ofDay.get(String(h)), ink.text, 2.5)]
        : []),
      ...(point ? [{ type: 'points', id: 'chosen', x: [point.t], y: [point.took / 60], color: ink.selected, shape: 'ring', size: 14, hit: false } as PlotMark] : []),
    ]
  }, [shown, mine, rest, picked, kind, byHour, due, ofDay, chosen])

  const legOf = (id: string, index: number) => (id === 'mine' ? mine[index] : id === 'rest' ? rest[index] : undefined)
  const kindName = kinds.find((k) => k.value === kind)!.label.toLowerCase()

  return (
    <ChartCard
      title={title}
      subtitle={
        <>
          A dot a run, at the time it set out. Lines are each hour’s median, left out under {FEW} runs. The band holds the middle 80% of {kindName}.
          {over > 0 && ` ${over} slower ${over === 1 ? 'run is' : 'runs are'} off the top.`}{' '}
          {!whole && (
            <button type="button" className={css.link} onClick={onWhole}>
              Back to the whole road
            </button>
          )}
        </>
      }
      legend={
        <Legend
          items={[
            ...(picked
              ? [
                  { label: formatDay(picked.day), color: ink.text, shape: 'line' as const },
                  { label: `all ${kindName}`, color: kindColor(kind), shape: 'line' as const },
                ]
              : kinds.map((k) => ({ label: k.label, color: k.color, shape: 'line' as const }))),
            ...(whole ? [{ label: `the timetable’s, ${kindName}`, color: ink.text, shape: 'dashes' as const }] : []),
          ]}
        />
      }
    >
      <Plot
        label={title}
        height={270}
        x={{ domain: [3 * HOUR, 28 * HOUR], kind: 'service-time' }}
        y={{ domain: [bottom, top], format: (m) => `${m} min` }}
        marks={marks}
        onClick={(hit) => {
          const leg = hit && legOf(hit.id, hit.index)
          if (leg) select({ type: 'run', day: leg.day, vid: leg.vid, stst: leg.stst })
        }}
        tooltip={({ id, index }) => {
          const leg = legOf(id, index)
          return leg ? (
            <TooltipRows
              title={`Bus ${leg.vid}, ${formatDay(leg.day)}`}
              rows={[
                { label: 'took', value: formatDuration(leg.took) },
                ...(Number.isNaN(leg.scheduled) ? [] : [{ label: 'scheduled', value: formatDuration(leg.scheduled) }]),
                { label: 'set out', value: formatServiceTime(leg.t) },
                { label: 'on average', value: mphOf(pace(leg.took, feet)) },
              ]}
            />
          ) : null
        }}
      />
    </ChartCard>
  )
}

const HOURS = Array.from({ length: 24 }, (_, i) => i + 4)
const hourNames = HOURS.map((h) => String(h % 24).padStart(2, '0'))
const hourTitle = (hour: number) => `${formatServiceTime(hour * HOUR)} to ${formatServiceTime((hour + 1) * HOUR)}`

function DaysByHour({ shown, days, picked, feet, onDay }: { shown: Leg[]; days: CompareDay[]; picked: string | undefined; feet: number; onDay: (day: string) => void }) {
  const cells = useMemo(() => summariesBy(shown, (l) => `${l.day}/${hourOf(l.t)}`, (l) => pace(l.took, feet)), [shown, feet])
  const at = (row: number, column: number) => cells.get(`${days[row]!.day}/${HOURS[column]}`)
  return (
    <ChartCard title="Each day by hour" subtitle="Median pace, in minutes to cover a mile. A small square has few runs behind it, a blank none. Click a day to set it against the others." legend={<Legend items={paceSteps} />}>
      <Heatmap
        label="Median pace by day and hour"
        rows={days.map((d) => (d.day === picked ? `▸ ${formatDay(d.day)}` : formatDay(d.day)))}
        columns={hourNames}
        rowHeight={24}
        labelWidth={88}
        minCell={14}
        value={(r, c) => at(r, c)?.mid}
        weight={(r, c) => weightOf(at(r, c)!.n, 5)}
        color={(v) => stepOf(paceSteps, v)}
        onCell={({ row: r }) => onDay(days[r]!.day)}
        tooltip={(cell) => {
          const found = at(cell.row, cell.column)
          const gaps = gapsOf(days[cell.row]!)
          return (
            <>
              <TooltipRows
                title={`${formatDay(days[cell.row]!.day)}, ${hourTitle(HOURS[cell.column]!)}`}
                rows={
                  found
                    ? [
                        { label: 'median', value: formatDuration((found.mid * feet * 60) / MILE) },
                        { label: 'on average', value: mphOf(found.mid) },
                        { label: found.n === 1 ? 'run' : 'runs', value: formatNumber(found.n) },
                      ]
                    : [{ label: '', value: 'no runs timed' }]
                }
              />
              {gaps && <p className={css.note}>That day: {gaps}.</p>}
            </>
          )
        }}
      />
    </ChartCard>
  )
}

type SegmentProps = {
  legs: Leg[]
  road: PatternRoad
  kind: Kind
  picked: CompareDay | undefined
  seg: number | undefined
  show: 'typical' | 'spread' | 'against'
  onShow: (show: 'typical' | 'spread' | 'against') => void
  onKind: (kind: Kind) => void
  onSegment: (seg: number) => void
}

function SegmentsByHour({ legs, road, kind, picked, seg, show, onShow, onKind, onSegment }: SegmentProps) {
  const { stops, cuts } = road
  const count = cuts.length - 1
  const feetOf = useMemo(() => cuts.slice(1).map((place, i) => stops[place]!.pdist - stops[cuts[i]!]!.pdist), [cuts, stops])
  const usual = useMemo(
    () => summariesBy(legs.filter((l) => l.kind === kind && l.day !== picked?.day), legKey, (l) => pace(l.took, feetOf[l.leg]!)),
    [legs, kind, picked, feetOf],
  )
  const mine = useMemo(
    () => (picked ? summariesBy(legs.filter((l) => l.day === picked.day), legKey, (l) => pace(l.took, feetOf[l.leg]!)) : usual),
    [legs, picked, usual, feetOf],
  )
  const segmentAt = (row: number) => count - 1 - row
  const at = (from: Map<string, Summary>, row: number, column: number) => from.get(`${segmentAt(row)}/${HOURS[column]}`)
  const value = (row: number, column: number) => {
    const found = at(mine, row, column)
    if (!found) return undefined
    if (show === 'typical') return found.mid
    if (show === 'spread') return found.n >= FEW ? found.high - found.low : undefined
    const other = at(usual, row, column)
    return other && other.n >= FEW ? found.mid - other.mid : undefined
  }
  const scale = show === 'typical' ? paceSteps : show === 'spread' ? spreadSteps : againstSteps
  const name = (row: number) => `${stops[cuts[segmentAt(row)]!]!.stpnm} to ${stops[cuts[segmentAt(row) + 1]!]!.stpnm}`
  const kindName = kinds.find((k) => k.value === kind)!.label
  const titles = {
    typical: `Where it is slow${picked ? `, ${formatDay(picked.day)}` : `, ${kindName.toLowerCase()}`}`,
    spread: `Where it varies most${picked ? `, ${formatDay(picked.day)}` : `, ${kindName.toLowerCase()}`}`,
    against: `${formatDay(picked?.day ?? '2026-01-01')} against other ${kindName.toLowerCase()}`,
  }
  return (
    <ChartCard
      title={titles[show]}
      subtitle={
        show === 'typical'
          ? 'Median minutes a mile, stops included, by where the bus is and the hour. The bus travels up. Click a row to see its runs above.'
          : show === 'spread'
            ? 'Minutes a mile between the quickest and the slowest tenth of runs. The bus travels up. Click a row to see its runs above.'
            : 'Minutes a mile more or less than the other days’ median. The bus travels up. Click a row to see its runs above.'
      }
      legend={
        <div className={css.controls}>
          <div>
            <Segmented label="Days" options={kinds} value={kind} onChange={onKind} />
            <Segmented
              label="Show"
              options={[
                { value: 'typical', label: 'Typical' },
                { value: 'spread', label: 'Spread' },
                ...(picked ? [{ value: 'against', label: 'Against others' } as const] : []),
              ]}
              value={show}
              onChange={onShow}
            />
          </div>
          <Legend items={scale} />
        </div>
      }
    >
      <Heatmap
        label={titles[show]}
        rows={Array.from({ length: count }, (_, row) => `${segmentAt(row) === seg ? '▸ ' : ''}${stops[cuts[segmentAt(row)]!]!.stpnm}`)}
        columns={hourNames}
        rowHeight={20}
        labelWidth={150}
        minCell={14}
        value={value}
        weight={(r, c) => weightOf(at(mine, r, c)?.n ?? 0, picked ? 5 : 15)}
        color={(v) => stepOf(scale, v)}
        onCell={({ row }) => onSegment(segmentAt(row))}
        tooltip={(cell) => {
          const found = at(mine, cell.row, cell.column)
          const other = at(usual, cell.row, cell.column)
          return (
            <TooltipRows
              title={`${name(cell.row)}, ${hourTitle(HOURS[cell.column]!)}`}
              rows={[
                { label: 'median', value: found ? `${found.mid.toFixed(1)} min a mile, ${mphOf(found.mid)}` : 'no runs' },
                ...(found && found.n >= FEW ? [{ label: 'middle 80%', value: `${found.low.toFixed(1)} to ${found.high.toFixed(1)}` }] : []),
                ...(picked ? [{ label: 'other days', value: other ? `${other.mid.toFixed(1)} min a mile` : 'no runs' }] : []),
                { label: 'runs behind it', value: formatNumber(found?.n ?? 0) },
              ]}
            />
          )
        }}
      />
    </ChartCard>
  )
}
