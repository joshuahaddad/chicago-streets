import { type ReactNode, useMemo } from 'react'
import { Plot, type PlotMark } from '@/chart/Plot'
import { arrow, json } from '@/lib/api'
import { type Table as ArrowTable, groups, numbers, strings } from '@/lib/arrow'
import { formatDelay, formatDistance, formatDuration } from '@/lib/format'
import { select, useSelection } from '@/lib/selection'
import { formatDay, formatServiceTime, fromServiceSeconds } from '@/lib/time'
import { heatRamp, ink, seriesColors } from '@/lib/tokens'
import { ApiError } from '@/lib/query'
import { useApi } from '@/lib/useApi'
import { useUrlState } from '@/lib/useUrlState'
import { Empty, ErrorState, Loading } from '@/ui/Async'
import { ChartCard } from '@/ui/Card'
import { Combobox } from '@/ui/Combobox'
import { Legend } from '@/ui/Legend'
import { type Column, Table } from '@/ui/Table'
import { TooltipRows } from '@/ui/Tooltip'
import { View } from '@/ui/View'
import type { PatternRoad } from './PatternMode'
import { type CompareDay, DayStrip } from './days'
import { params } from './params'
import { type TripRun, farthestOff, groupByTimetable, usualPath } from './trip'
import css from './compare.module.css'

type TripRow = { stst: number; runs: number; days: number; which: string[]; median_s: number; spread_s: number }

const UNSURE_S = 120
const ODD_COLOR = seriesColors[1]

function readRuns(table: ArrowTable, stst: number): TripRun[] {
  const day = strings(table, 'day')
  const vid = strings(table, 'vid')
  const place = numbers(table, 'place')
  const arrived = numbers(table, 'arrived_at')
  const left = numbers(table, 'departed_at')
  const due = numbers(table, 'due_s')
  const bracket = numbers(table, 'bracket_s')
  return groups(day, vid).map(({ start, end }) => {
    const zero = fromServiceSeconds(day[start]!, stst)
    return {
      day: day[start]!,
      vid: vid[start]!,
      stops: Array.from({ length: end - start }, (_, k) => {
        const i = start + k
        return { place: place[i]!, arrived: (arrived[i]! - zero) / 1000, left: (left[i]! - zero) / 1000, due: due[i]!, bracket: bracket[i]! }
      }),
    }
  })
}

type Props = { days: CompareDay[]; modes: ReactNode; rt: string | undefined; pid: number }

export function TripMode({ days, modes, rt, pid }: Props) {
  const [state, set] = useUrlState(params)
  const selection = useSelection()
  const road = useApi(json<PatternRoad>(`/api/compare/pattern/${pid}`, { rt }))
  const trips = useApi(json<TripRow[]>(`/api/compare/trips/${pid}`, { rt }))
  const wanted = state.start ?? (selection?.type === 'run' ? selection.stst : undefined)
  // The trip with most days behind it, and of those the one that varied most.
  const best = useMemo(() => trips.data?.toSorted((a, b) => b.days - a.days || b.spread_s - a.spread_s)[0]?.stst, [trips.data])
  const stst = wanted ?? best
  const runs = useApi(stst === undefined ? null : arrow(`/api/compare/trip/${pid}/${stst}`, { rt }), { keep: false })

  const picker = trips.data && (
    <Combobox
      label="Trip at"
      placeholder="Pick a start"
      value={trips.data.some((t) => t.stst === stst) ? stst : undefined}
      options={trips.data.map((t) => ({
        value: t.stst,
        label: formatServiceTime(t.stst),
        note: `${t.days} ${t.days === 1 ? 'day' : 'days'}, ${Math.round(t.spread_s / 60)} min apart`,
      }))}
      onChange={(start) => set({ start })}
    />
  )
  const toolbar = <>{modes}{picker}</>
  if (stst !== undefined && runs.error instanceof ApiError && runs.error.status === 404) {
    return <View toolbar={toolbar}><Empty title={`No bus started this pattern at ${formatServiceTime(stst)}`}>Pick another start above.</Empty></View>
  }
  const failed = [road, trips, runs].find((r) => r.error)
  if (failed) return <View toolbar={toolbar}><ErrorState error={failed.error!} onRetry={failed.reload} /></View>
  if (!road.data || !trips.data || (stst !== undefined && !runs.data)) return <View toolbar={toolbar}><Loading label="Loading the trip" /></View>
  if (stst === undefined || !runs.data) return <View toolbar={modes}><Empty title="No trip of this pattern was timed end to end" /></View>
  return <Trip days={days} toolbar={toolbar} road={road.data} table={runs.data} stst={stst} />
}

type Row = { run: TripRun; first: number; last: number; off: number }

const columns: Column<Row>[] = [
  { key: 'day', header: 'Day', width: '104px', render: (r) => formatDay(r.run.day), sort: (r) => r.run.day },
  { key: 'bus', header: 'Bus', width: '54px', render: (r) => r.run.vid, sort: (r) => r.run.vid },
  { key: 'first', header: 'At first', align: 'right', width: 'minmax(92px, 1fr)', render: (r) => formatDelay(r.first), sort: (r) => r.first },
  { key: 'last', header: 'At the end', align: 'right', width: 'minmax(92px, 1fr)', render: (r) => formatDelay(r.last), sort: (r) => r.last },
  {
    key: 'off',
    header: 'Strayed',
    align: 'right',
    width: 'minmax(86px, 1fr)',
    render: (r) => `${r.off > 0 ? '+' : ''}${formatDuration(Math.round(r.off / 60) * 60)}`,
    sort: (r) => Math.abs(r.off),
  },
]

const key = (run: TripRun) => `${run.day}/${run.vid}`
const dayList = (all: string[]) => all.toSorted().map((d) => formatDay(d)).join('; ')

function Trip({ days, toolbar, road, table, stst }: { days: CompareDay[]; toolbar: ReactNode; road: PatternRoad; table: ArrowTable; stst: number }) {
  const [state, set] = useUrlState(params)
  const selection = useSelection()
  const { stops } = road
  const every = useMemo(() => readRuns(table, stst), [table, stst])
  const { groups: timetables, unknown } = useMemo(() => groupByTimetable(every), [every])
  const wantedDay = state.d ?? (selection?.type === 'run' ? selection.day : undefined)
  const timetable = timetables.find((t) => wantedDay && t.days.includes(wantedDay)) ?? timetables[0]
  const runs = useMemo(() => (timetable ? every.filter((r) => timetable.days.includes(r.day)) : every), [every, timetable])
  const usual = useMemo(() => usualPath(runs), [runs])
  const rows = useMemo<Row[]>(
    () =>
      runs.map((run) => {
        const timed = run.stops.filter((s) => !Number.isNaN(s.due))
        return {
          run,
          first: timed.length ? timed[0]!.left - timed[0]!.due : Number.NaN,
          last: timed.length ? timed.at(-1)!.left - timed.at(-1)!.due : Number.NaN,
          off: farthestOff(run, usual),
        }
      }),
    [runs, usual],
  )
  const odd = rows.length >= 4 ? rows.toSorted((a, b) => Math.abs(b.off) - Math.abs(a.off))[0]! : undefined
  const picked = rows.find((r) => r.run.day === wantedDay && (selection?.type !== 'run' || selection.day !== wantedDay || selection.vid === r.run.vid))
  const byKey = useMemo(() => new Map(rows.map((r) => [key(r.run), r])), [rows])
  const counts = useMemo(() => {
    const out = new Map<string, number>()
    for (const run of every) out.set(run.day, (out.get(run.day) ?? 0) + 1)
    return out
  }, [every])

  const domain = useMemo<[number, number]>(() => {
    const all = runs.flatMap((r) => r.stops.flatMap((s) => [s.arrived, s.left])).filter((t) => !Number.isNaN(t))
    return [Math.floor(Math.min(0, ...all) / 300) * 5, Math.ceil(Math.max(...all) / 300) * 5]
  }, [runs])

  const marks = useMemo<PlotMark[]>(() => {
    const drawn: PlotMark[] = []
    const path = (row: Row, color: string, width: number): PlotMark => {
      const x: number[] = []
      const y: number[] = []
      for (const [i, stop] of row.run.stops.entries()) {
        const before = row.run.stops[i - 1]
        if (before && (stop.bracket > UNSURE_S || stop.place - before.place > 1)) {
          x.push(Number.NaN)
          y.push(Number.NaN)
        }
        const feet = stops[stop.place]!.pdist
        x.push((Number.isNaN(stop.arrived) ? stop.left : stop.arrived) / 60, stop.left / 60)
        y.push(feet, feet)
      }
      return { type: 'line', id: key(row.run), x, y, color, width }
    }
    for (const row of rows) if (row !== odd && row !== picked) drawn.push(path(row, heatRamp[3], 1.5))
    if (odd && odd !== picked) drawn.push(path(odd, ODD_COLOR, 2.5))
    if (picked) drawn.push(path(picked, ink.selected, 3))
    if (timetable) {
      const due = [...timetable.due].toSorted((a, b) => a[0] - b[0])
      drawn.push({
        type: 'draw',
        id: 'timetable',
        draw: (ctx, scale) => {
          ctx.strokeStyle = ink.text
          ctx.lineWidth = 1.5
          ctx.setLineDash([5, 4])
          ctx.beginPath()
          for (const [place, at] of due) ctx.lineTo(scale.x(at / 60), scale.y(stops[place]!.pdist))
          ctx.stroke()
        },
      })
    }
    return drawn
  }, [rows, odd, picked, timetable, stops])

  const open = (run: TripRun) => {
    select({ type: 'run', day: run.day, vid: run.vid, stst })
    set({ d: undefined, start: stst })
  }
  const rest = timetables.filter((t) => t !== timetable)

  return (
    <View
      layout="scroll"
      toolbar={
        <>
          {toolbar}
          <DayStrip days={days} counts={counts} unit="buses on this trip" picked={wantedDay} onPick={(d) => {
            if (selection) select(null)
            set({ d, start: stst })
          }} />
        </>
      }
    >
      <p className={css.lead}>
        <b>
          The {formatServiceTime(stst)} on route {road.rt} {road.rtdir.toLowerCase()}
        </b>
        , matched on route, pattern {road.pid}{timetable ? ', start time and the timetable at every stop' : ' and start time'}.{' '}
        {timetable
          ? `${timetable.days.length} ${timetable.days.length === 1 ? 'day is' : 'days are'} the same trip. `
          : 'None of its runs matched a scheduled trip, so nothing says that the days had one timetable. '}
        {rest.length > 0 && `Left out, because a bus starts then on another timetable: ${rest.map((t) => dayList(t.days)).join('; ')}. `}
        {timetable && unknown.length > 0 && `Left out, with no scheduled trip matched: ${dayList(unknown)}.`}
      </p>
      <div className={css.trip}>
        <ChartCard
          title="Each day’s path"
          subtitle="Distance against minutes since the scheduled start. A break in a line is a silence over two minutes."
          legend={
            <Legend
              items={[
                ...(picked ? [{ label: formatDay(picked.run.day), color: ink.selected, shape: 'line' as const }] : []),
                ...(odd && odd !== picked ? [{ label: `${formatDay(odd.run.day)}, farthest from the usual`, color: ODD_COLOR, shape: 'line' as const }] : []),
                { label: 'the other days', color: heatRamp[3], shape: 'line' },
                ...(timetable ? [{ label: 'the timetable', color: ink.text, shape: 'dashes' as const }] : []),
              ]}
            />
          }
        >
          <Plot
            label="Distance against minutes since the scheduled start, one line a day"
            height={560}
            zoom="xy"
            x={{ domain, format: (m) => `${m} min` }}
            y={{ domain: [0, road.ln], ticks: stops.map((s) => ({ value: s.pdist, label: s.stpnm })) }}
            marks={marks}
            onClick={(hit) => {
              const row = hit && byKey.get(hit.id)
              if (row) open(row.run)
            }}
            tooltip={({ id, x, y }) => {
              const row = byKey.get(id)
              const at = row?.run.stops.find((s) => stops[s.place]!.pdist === y)
              return row && at ? (
                <TooltipRows
                  title={`${formatDay(row.run.day)}, bus ${row.run.vid}`}
                  rows={[
                    { label: 'stop', value: stops[at.place]!.stpnm },
                    { label: 'clock', value: formatServiceTime(stst + x * 60, { withSeconds: true }) },
                    { label: 'against schedule', value: formatDelay(at.left - at.due) },
                    { label: 'along the pattern', value: formatDistance(y) },
                  ]}
                />
              ) : null
            }}
          />
        </ChartCard>
        <ChartCard title="Each day in numbers" subtitle="Against the timetable where it was first and last timed, and the most it strayed from the days’ median.">
          <div className={css.tripTable}>
            <Table label="Days" rows={rows} columns={columns} rowKey={(r) => key(r.run)} onRow={(r) => open(r.run)} selected={picked && key(picked.run)} sort={{ key: 'off', desc: true }} />
          </div>
        </ChartCard>
      </div>
    </View>
  )
}
