import { type ReactNode, useMemo } from 'react'
import { Plot, type PlotMark } from '@/chart/Plot'
import { api, arrow, json } from '@/lib/api'
import { type Table, numbers, strings } from '@/lib/arrow'
import { formatDelay, formatDistance, formatDuration, formatNumber } from '@/lib/format'
import { select, useSelection } from '@/lib/selection'
import { HOUR, formatDay, formatServiceTime, toServiceSeconds } from '@/lib/time'
import { delayColor, delaySteps, ink } from '@/lib/tokens'
import { useApi } from '@/lib/useApi'
import { useUrlState } from '@/lib/useUrlState'
import { ErrorState, Loading } from '@/ui/Async'
import { ChartCard } from '@/ui/Card'
import { Combobox } from '@/ui/Combobox'
import { Legend } from '@/ui/Legend'
import { TooltipRows } from '@/ui/Tooltip'
import { View } from '@/ui/View'
import { type CompareDay, DayStrip, type Kind, kinds, unrecorded } from './days'
import { params } from './params'
import { FEW, type Summary, hourOf, summarise, waitsByHour } from './stats'
import css from './compare.module.css'

type StopInfo = { stpid: string; stpnm: string; routes: { rt: string; departures: number }[]; rt: string }
type Left = { day: string; row: number; kind: Kind; vid: string; stst: number; t: number; delay: number }

type Props = { days: CompareDay[]; modes: ReactNode; rt: string | undefined; pid: number | undefined }

export function StopMode({ days, modes, rt, pid }: Props) {
  const [state, set] = useUrlState(params)
  const selection = useSelection()
  const pattern = useApi(pid ? api.pattern(pid) : null)
  const stops = useMemo(() => pattern.data?.points.filter((p) => p.typ === 'S') ?? [], [pattern.data])
  const stpid = state.stop ?? (selection?.type === 'stop' ? selection.stpid : (stops[Math.floor(stops.length / 2)]?.stpid ?? undefined))
  const info = useApi(stpid ? json<StopInfo>(`/api/compare/stop/${encodeURIComponent(stpid)}`, { rt }) : null, { keep: false })
  const table = useApi(info.data && stpid ? arrow(`/api/compare/stop/${encodeURIComponent(info.data.stpid)}/departures`, { rt: info.data.rt }) : null, { keep: false })
  const options = useMemo(() => {
    const seen = new Set<string>()
    return stops.flatMap((s) => {
      if (!s.stpid || seen.has(s.stpid)) return []
      seen.add(s.stpid)
      return [{ value: s.stpid, label: s.stpnm ?? s.stpid, note: formatDistance(s.pdist) }]
    })
  }, [stops])
  const toolbar = (
    <>
      {modes}
      {options.length > 0 && <Combobox label="Stop" placeholder="Another stop" value={stpid} options={options} onChange={(stop) => set({ stop })} />}
    </>
  )
  const failed = [pattern, info, table].find((r) => r.error)
  if (failed) return <View toolbar={toolbar}><ErrorState error={failed.error!} onRetry={failed.reload} /></View>
  if (!info.data || !table.data) return <View toolbar={toolbar}><Loading label="Loading departures" /></View>
  return <Stop days={days} toolbar={toolbar} info={info.data} table={table.data} />
}

function Stop({ days, toolbar, info, table }: { days: CompareDay[]; toolbar: ReactNode; info: StopInfo; table: Table }) {
  const [state, set] = useUrlState(params)
  const selection = useSelection()
  const chosen = selection?.type === 'run' ? selection : undefined
  const left = useMemo<Left[]>(() => {
    const rowOf = new Map(days.map((d, i) => [d.day, i]))
    const day = strings(table, 'day')
    const vid = strings(table, 'vid')
    const stst = numbers(table, 'stst')
    const at = numbers(table, 'left')
    const delay = numbers(table, 'delay_s')
    return [...day].flatMap((d, i) => {
      const row = rowOf.get(d!)
      // A day exported since the list of days was read.
      if (row === undefined) return []
      return { day: d!, row, kind: days[row]!.kind, vid: vid[i]!, stst: stst[i]!, t: toServiceSeconds(d!, at[i]!), delay: delay[i]! }
    })
  }, [table, days])
  const counts = useMemo(() => {
    const out = new Map<string, number>()
    for (const l of left) out.set(l.day, (out.get(l.day) ?? 0) + 1)
    return out
  }, [left])
  const picked = days.find((d) => d.day === state.d)
  const open = (l: Left) => select({ type: 'run', day: l.day, vid: l.vid, stst: l.stst })

  const strips = useMemo<PlotMark[]>(() => {
    const y = (row: number) => days.length - 1 - row
    return [
      {
        type: 'draw',
        id: 'rows',
        draw: (ctx, scale) => {
          const half = (scale.y(0) - scale.y(1)) / 2
          days.forEach((day, row) => {
            const middle = scale.y(y(row))
            ctx.fillStyle = ink.grid
            for (const gap of unrecorded(day)) ctx.fillRect(scale.x(gap.from), middle - half + 1, scale.x(gap.to) - scale.x(gap.from), 2 * half - 2)
            if (day.day === picked?.day) {
              ctx.strokeStyle = ink.selected
              ctx.strokeRect(scale.x(0), middle - half, scale.x(29 * HOUR) - scale.x(0), 2 * half)
            }
          })
          ctx.lineWidth = 2
          for (const l of left) {
            const isChosen = chosen && l.day === chosen.day && l.vid === chosen.vid && l.stst === chosen.stst
            const x = scale.x(l.t)
            const middle = scale.y(y(l.row))
            if (isChosen) {
              ctx.fillStyle = ink.selected
              ctx.fillRect(x - 4, middle - half, 8, 2 * half)
            }
            ctx.strokeStyle = delayColor(l.delay)
            ctx.beginPath()
            const reach = Number.isNaN(l.delay) ? half / 3 : half - 3
            ctx.moveTo(x, middle - reach)
            ctx.lineTo(x, middle + reach)
            ctx.stroke()
          }
        },
      },
      { type: 'points', id: 'left', x: left.map((l) => l.t), y: left.map((l) => y(l.row)), color: 'transparent', size: 1 },
    ]
  }, [left, days, picked, chosen])

  return (
    <View
      layout="scroll"
      toolbar={
        <>
          {toolbar}
          <DayStrip days={days} counts={counts} unit="departures" picked={picked?.day} onPick={(d) => set({ d })} />
        </>
      }
    >
      <p className={css.lead}>
        <b>
          Route {info.rt} at {info.stpnm}
        </b>
        , stop {info.stpid}. {formatNumber(left.length)} departures, whichever pattern the bus was on.{' '}
        {info.routes.length > 1 && `Also here, and left out: ${info.routes.filter((r) => r.rt !== info.rt).map((r) => `route ${r.rt}`).join(', ')}.`}
      </p>
      <ChartCard
        title="Every departure"
        subtitle="A mark a bus. Marks that touch are bunched, white is a wait, grey was not recorded or is mostly without labels. A short mark is a bus with no scheduled trip matched."
        legend={<Legend title="Against schedule" items={delaySteps} />}
      >
        <Plot
          label="Departures by day and time"
          height={days.length * 19 + 50}
          x={{ domain: [3 * HOUR, 28 * HOUR], kind: 'service-time' }}
          y={{ domain: [-0.5, days.length - 0.5], ticks: days.map((d, row) => ({ value: days.length - 1 - row, label: formatDay(d.day) })).toReversed() }}
          marks={strips}
          onClick={(hit) => hit && open(left[hit.index]!)}
          tooltip={({ index }) => {
            const l = left[index]!
            const before = left[index - 1]
            return (
              <TooltipRows
                title={`Bus ${l.vid}, ${formatDay(l.day)}`}
                rows={[
                  { label: 'left', value: formatServiceTime(l.t, { withSeconds: true }) },
                  { label: 'against schedule', value: formatDelay(l.delay) },
                  { label: 'after the bus before', value: formatDuration(before?.day === l.day ? l.t - before.t : null) },
                ]}
              />
            )
          }}
        />
      </ChartCard>
      <ByHour days={days} left={left} picked={picked} />
    </View>
  )
}

/** The two lines a rider asks about: how late the buses are, and how long the wait is. */
function ByHour({ days, left, picked }: { days: CompareDay[]; left: Left[]; picked: CompareDay | undefined }) {
  const delays = useMemo(() => {
    const byKind = new Map<string, number[]>()
    const add = (key: string, value: number) => byKind.set(key, [...(byKind.get(key) ?? []), value])
    for (const l of left) {
      if (Number.isNaN(l.delay)) continue
      add(`${l.kind}/${hourOf(l.t)}`, l.delay / 60)
      if (l.day === picked?.day) add(`day/${hourOf(l.t)}`, l.delay / 60)
    }
    return new Map([...byKind].map(([key, values]) => [key, summarise(values)]))
  }, [left, picked])
  const waits = useMemo(() => {
    const byKind = new Map<string, number[]>()
    for (const day of days) {
      const gaps = unrecorded(day)
      const times = left.filter((l) => l.day === day.day).map((l) => l.t)
      for (const [hour, wait] of waitsByHour(times, (from, to) => gaps.some((g) => from < g.to && to > g.from))) {
        for (const key of [`${day.kind}/${hour}`, ...(day.day === picked?.day ? [`day/${hour}`] : [])]) {
          byKind.set(key, [...(byKind.get(key) ?? []), wait / 60])
        }
      }
    }
    return new Map([...byKind].map(([key, values]) => [key, summarise(values)]))
  }, [days, left, picked])
  const lines = [
    ...kinds.map((k) => ({ key: k.value as string, label: k.label, color: k.color })),
    ...(picked ? [{ key: 'day', label: formatDay(picked.day), color: ink.text as string }] : []),
  ]
  const legend = <Legend items={lines.map((l) => ({ ...l, shape: 'line' as const }))} />
  return (
    <div className={css.maps}>
      <ChartCard title="How late, by hour" subtitle={`Each hour’s median minutes against schedule. A hollow point has under ${FEW} departures behind it.`} legend={legend}>
        <HourLines label="Median delay by hour" of={delays} lines={lines} unit="departures" zero format={(m) => formatDelay(m * 60)} />
      </ChartCard>
      <ChartCard
        title="How long the wait, by hour"
        subtitle={`Average wait of a rider who turns up at any moment, the median over days. A hollow point has under ${FEW} days behind it.`}
        legend={legend}
      >
        <HourLines label="Average wait by hour" of={waits} lines={lines} unit="days" format={(m) => formatDuration(m * 60)} />
      </ChartCard>
    </div>
  )
}

const HOURS = Array.from({ length: 25 }, (_, i) => i + 3)

type LinesProps = {
  label: string
  of: Map<string, Summary>
  lines: { key: string; label: string; color: string }[]
  unit: string
  zero?: boolean
  format: (value: number) => string
}

function HourLines({ label, of, lines, unit, zero = false, format }: LinesProps) {
  const values = lines.flatMap((l) => HOURS.map((h) => of.get(`${l.key}/${h}`)?.mid ?? 0))
  const low = Math.floor(Math.min(0, ...values)) - (zero ? 1 : 0)
  const high = Math.ceil(Math.max(1, ...values)) + 1
  const marks = useMemo<PlotMark[]>(
    () => [
      ...(zero ? [{ type: 'rule', id: 'zero', axis: 'y', at: 0, label: 'on schedule' } as const] : []),
      ...lines.flatMap(({ key, color }): PlotMark[] => {
        const x = HOURS.map((h) => (h + 0.5) * HOUR)
        const at = HOURS.map((h) => of.get(`${key}/${h}`))
        const y = at.map((s) => s?.mid ?? Number.NaN)
        return [
          { type: 'line', id: `${key} line`, x, y, color, width: 2, hit: false },
          { type: 'points', id: key, x, y, color, shape: (i) => ((at[i]?.n ?? 0) < FEW ? 'ring' : 'circle'), size: 8 },
        ]
      }),
    ],
    [of, lines, zero],
  )
  return (
    <Plot
      label={label}
      height={250}
      zoom="none"
      x={{ domain: [3 * HOUR, 28 * HOUR], kind: 'service-time' }}
      y={{ domain: [low, high], format: (m) => `${m} min` }}
      marks={marks}
      tooltip={({ id, x }) => {
        const hour = hourOf(x)
        const found = of.get(`${id}/${hour}`)
        return found ? (
          <TooltipRows
            title={`${lines.find((l) => l.key === id)!.label}, ${formatServiceTime(hour * HOUR)} to ${formatServiceTime((hour + 1) * HOUR)}`}
            rows={[
              { label: 'median', value: format(found.mid) },
              { label: 'middle 80%', value: `${format(found.low)} to ${format(found.high)}` },
              { label: `${unit} behind it`, value: formatNumber(found.n) },
            ]}
          />
        ) : null
      }}
    />
  )
}
