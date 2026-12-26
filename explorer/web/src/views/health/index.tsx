import { useCallback, useMemo } from 'react'
import { json } from '@/lib/api'
import { formatNumber, formatPercent } from '@/lib/format'
import { useDay, useScope } from '@/lib/selection'
import { formatDay, formatServiceTime } from '@/lib/time'
import { ink } from '@/lib/tokens'
import { useApi } from '@/lib/useApi'
import { useUrlState } from '@/lib/useUrlState'
import { Async } from '@/ui/Async'
import { StatRow, StatTile } from '@/ui/StatTile'
import { TooltipRows } from '@/ui/Tooltip'
import { View } from '@/ui/View'
import { Segmented } from '@/ui/controls'
import { Behind, placeName, showBehind } from './Behind'
import { type Fill, Grid, type Place } from './Grid'
import { Measures } from './Measures'
import { Evidence, Shape } from './Shape'
import {
  type By,
  type Cell,
  type GridData,
  type Measure,
  type MeasureId,
  type Overview,
  against,
  colorOf,
  counted,
  family,
  measureOf,
} from './measures'
import { go, params } from './state'
import styles from './health.module.css'

const MIDNIGHT = '24'
const shortDay = (day: string) => formatDay(day).split(', ')[1]!

/** A dot for each other day of the kind, and a bar for this one. */
function Dots({ value, others }: { value: number | null; others: number[] }) {
  const all = value === null ? others : [...others, value]
  const min = Math.min(...all)
  const max = Math.max(...all)
  const x = (v: number) => (max === min ? 50 : 4 + ((v - min) / (max - min)) * 92)
  return (
    <svg className={styles.dots} height={12} aria-hidden>
      <line x1="4%" x2="96%" y1={6} y2={6} stroke={ink.grid} />
      {others.map((v, i) => (
        // oxlint-disable-next-line react/no-array-index-key -- the days are in order, and two can be equal
        <circle key={i} cx={`${x(v)}%`} cy={6} r={3} fill={ink.axis} />
      ))}
      {value !== null && <rect x={`${x(value)}%`} y={0} width={3} height={12} fill={ink.text} />}
    </svg>
  )
}

function Tiles({ overview, day }: { overview: Overview; day: string }) {
  const kind = overview.days.find((d) => d.day === day)?.kind ?? 'weekday'
  const runsOf = (d: string) => overview.figures.find((f) => f.measure === 'no_trip' && f.day === d)?.of ?? null
  const tile = (id: MeasureId, label: string, flip = false) => {
    const { value, others, usual, stands } = against(overview, id, day)
    const turn = (v: number) => (flip ? 1 - v : v)
    return {
      id,
      label,
      stands,
      text: formatPercent(value === null ? null : turn(value)),
      usual: formatPercent(usual === null ? null : turn(usual)),
      value: value === null ? null : turn(value),
      others: others.map(turn),
    }
  }
  const alike = overview.days.filter((d) => d.kind === kind && d.exported && d.day !== day).map((d) => runsOf(d.day)!)
  const runs = runsOf(day)
  const sorted = alike.toSorted((a, b) => a - b)
  const tiles = [
    tile('no_label', 'Stops labelled', true),
    tile('bracket_600', 'Brackets over 10 min'),
    tile('no_trip', 'Runs with no trip'),
    {
      id: 'pings' as MeasureId,
      label: 'Runs',
      stands: false,
      text: formatNumber(runs),
      usual: formatNumber(sorted[Math.floor(sorted.length / 2)]),
      value: runs,
      others: alike,
    },
  ]
  return (
    <StatRow>
      {tiles.map((t) => (
        <button key={t.label} type="button" className={styles.tile} onClick={() => go({ m: t.id })}>
          <StatTile
            label={t.label}
            value={t.text}
            {...(t.stands ? { tone: 'bad' as const } : {})}
            note={
              <>
                {t.others.length ? `usually ${t.usual}` : `the only ${kind}`}
                {t.others.length > 0 && <Dots value={t.value} others={t.others} />}
              </>
            }
          />
        </button>
      ))}
    </StatRow>
  )
}

function Key({ measure }: { measure: Measure }) {
  const { colors, labels } = measure.scale
  return (
    <div className={styles.key}>
      <div className={styles.ramp}>
        {colors.map((color, i) => (
          <span key={color}>
            <i style={{ background: color }} />
            <small>{labels[i]}</small>
          </span>
        ))}
      </div>
      <span className={styles.keyItem}>
        <svg width={26} height={14} aria-hidden>
          <rect x={0} y={4} width={5} height={5} fill={ink.muted} />
          <rect x={11} y={0} width={14} height={14} fill={ink.muted} />
        </svg>
        few runs, many
      </span>
      <span className={styles.keyItem}>
        <i className={styles.hatch} /> no data
      </span>
    </div>
  )
}

const BY: Record<By, string> = { 'day-hour': 'Day by hour', 'route-hour': 'Route by hour', 'route-day': 'Route by day' }

type HeatProps = { id: MeasureId; by: By; day: string; hour: number | undefined; rt: string | undefined; overview: Overview }

/** The size a cell is drawn at: whole from a tenth of a busy cell's runs, and never under 12. */
function sizing(cells: Cell[]): (runs: number) => number {
  const runs = cells.filter((c) => c.column !== null && c.runs > 0).map((c) => c.runs).toSorted((a, b) => a - b)
  const enough = Math.max(12, (runs[Math.floor(runs.length * 0.9)] ?? 0) / 10)
  return (n) => Math.max(0.3, Math.min(1, Math.sqrt(n / enough)))
}

function Heat({ data, day, hour, rt, overview }: Omit<HeatProps, 'id' | 'by'> & { data: GridData }) {
  const { measure: id, by } = data
  const measure = measureOf(id)
  const dayOf = useCallback((place: Place) => (by === 'day-hour' ? place.row : by === 'route-day' ? place.column! : day), [by, day])
  const hourOf = (place: Place) => (by === 'route-day' || place.column === null ? undefined : Number(place.column))
  const routeOf = (place: Place) => (by === 'day-hour' ? rt : place.row)

  const cells = useMemo(() => new Map(data.cells.map((c) => [`${c.row}/${c.column}`, c])), [data])
  const size = useMemo(() => sizing(data.cells), [data])
  const exported = useMemo(() => new Set(overview.days.filter((d) => d.exported).map((d) => d.day)), [overview])

  const fill = useCallback(
    (place: Place): Fill => {
      const cell = cells.get(`${place.row}/${place.column}`)
      if (cell && cell.value !== null) return { color: colorOf(measure, cell.value), size: place.column === null ? 1 : size(cell.runs) }
      return !exported.has(dayOf(place)) || (cell && (cell.runs > 0 || (cell.trips ?? 0) > 0)) ? 'nothing-heard' : null
    },
    [cells, measure, size, exported, dayOf],
  )

  const tooltip = (place: Place) => {
    const cell = cells.get(`${place.row}/${place.column}`)
    const title = placeName(dayOf(place), hourOf(place) ?? null, routeOf(place))
    if (!exported.has(dayOf(place))) return <TooltipRows title={title} rows={[{ label: 'this day isn’t exported', value: 'No data' }]} />
    if (cell && cell.value !== null) {
      return (
        <TooltipRows
          title={title}
          rows={[
            { label: measure.label.toLowerCase(), value: measure.format(cell.value) },
            { label: '', value: counted(id, cell) },
            ...(measure.unit === 'runs' || measure.unit === 'trips' ? [] : [{ label: cell.runs === 1 ? 'run' : 'runs', value: formatNumber(cell.runs) }]),
          ]}
        />
      )
    }
    if (cell && cell.runs > 0) return <TooltipRows title={title} rows={[{ label: 'with nothing to judge it by', value: 'Not known' }]} />
    if (cell?.trips) return <TooltipRows title={title} rows={[{ label: `though ${formatNumber(cell.trips)} trips were due`, value: 'Nothing heard' }]} />
    return <TooltipRows title={title} rows={[{ label: 'and no trip due', value: 'Nothing here' }]} />
  }

  const pick = (place: Place) => {
    const next = { day: dayOf(place), hour: hourOf(place) }
    if (!exported.has(next.day) || !cells.has(`${place.row}/${place.column}`)) return
    go(by === 'day-hour' ? next : { ...next, rt: place.row })
    showBehind()
  }

  const column = by === 'route-day' ? day : hour === undefined ? null : String(hour)
  const selected = by === 'day-hour' ? { row: day, column } : rt ? { row: rt, column } : undefined
  const kinds = useMemo(() => new Map(overview.days.map((d) => [d.day, d.kind])), [overview])
  return (
    <Grid
      label={`${measure.label}, ${BY[by].toLowerCase()}`}
      rows={data.rows}
      columns={data.columns}
      rowLabel={(row) => (by === 'day-hour' ? <span data-weekend={kinds.get(row) !== 'weekday' || undefined}>{formatDay(row)}</span> : row)}
      columnLabel={(c, i) =>
        by === 'route-day' ? (i === 0 || c.endsWith('-01') ? shortDay(c) : String(Number(c.slice(-2)))) : formatServiceTime(Number(c) * 3600).slice(0, 2)
      }
      ruleBefore={by === 'route-day' ? undefined : MIDNIGHT}
      whole={by === 'route-day' ? undefined : 'Day'}
      fill={fill}
      tooltip={tooltip}
      onPick={pick}
      selected={selected}
    />
  )
}

function HeatCard({ id, by, day, hour, rt, overview }: HeatProps) {
  const measure = measureOf(id)
  const { parent, cuts } = family(id)
  const grid = useApi(
    json<GridData>('/api/health/grid', { measure: id, by, day: by === 'route-hour' ? day : undefined, rt: by === 'day-hour' ? rt : undefined }),
  )
  const where = by === 'route-hour' ? `, ${formatDay(day)}` : by === 'day-hour' && rt ? `, route ${rt}` : ''
  return (
    <section className={`card ${styles.heat}`} aria-label={measure.label}>
      <header className={styles.heatHead}>
        <h2>
          {measureOf(parent).label}
          {where}
        </h2>
        <Segmented label="Heatmap" options={(Object.keys(BY) as By[]).map((value) => ({ value, label: BY[value] }))} value={by} onChange={(next) => go({ by: next })} />
        <p>{measure.means}</p>
      </header>
      {cuts.length > 0 && (
        <div className={styles.cuts}>
          <Segmented label="Which" options={cuts.map((value) => ({ value, label: value === parent ? 'All' : measureOf(value).label }))} value={id} onChange={(m) => go({ m })} />
        </div>
      )}
      <Key measure={measure} />
      <div className={styles.heatBody}>
        <Async result={grid} label="the heatmap">
          {(data) => <Heat data={data} day={day} hour={hour} rt={rt} overview={overview} />}
        </Async>
      </div>
      {by !== 'day-hour' && <p className={styles.foot}>Worst routes first, a route with few runs lower down than one with many.</p>}
    </section>
  )
}

export default function Health() {
  const day = useDay()
  const { rt } = useScope()
  const [{ m, by, hour }] = useUrlState(params)
  const overview = useApi(json<Overview>('/api/health/overview', { rt }))
  return (
    <View layout="scroll">
      <Async result={overview} label="every day (up to 20 seconds when they are all new)">
        {(data) => {
          const kind = data.days.find((d) => d.day === day)?.kind ?? 'weekday'
          const others = data.days.filter((d) => d.kind === kind && d.exported && d.day !== day).length
          return (
            <div className={styles.page}>
              <Measures overview={data} chosen={m} day={day} />
              <div className={styles.main}>
                <div className={styles.parts}>
                  <div className={styles.tiles}>
                    <h2>
                      {formatDay(day)}
                      {rt ? `, route ${rt}` : ''} <span className="muted">{others === 0 ? `the only ${kind} so far` : `against ${others} other ${kind}${others === 1 ? '' : 's'}`}</span>
                    </h2>
                    <Tiles overview={data} day={day} />
                  </div>
                  <HeatCard id={m} by={by} day={day} hour={hour} rt={rt} overview={data} />
                  <Behind id={m} day={day} hour={by === 'route-day' ? undefined : hour} rt={rt} />
                  <div className={styles.spread}>
                    {measureOf(m).shape ? <Shape id={m} day={day} rt={rt} kind={kind} /> : <Evidence overview={data} day={day} rt={rt} />}
                  </div>
                </div>
              </div>
            </div>
          )
        }}
      </Async>
    </View>
  )
}
