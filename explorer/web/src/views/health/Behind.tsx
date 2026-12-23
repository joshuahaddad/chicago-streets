import { Play } from 'lucide-react'
import { useMemo } from 'react'
import { json } from '@/lib/api'
import { formatDuration, formatNumber } from '@/lib/format'
import { viewHref } from '@/lib/links'
import { formatDay, formatServiceTime, toServiceSeconds } from '@/lib/time'
import type { RunId } from '@/lib/types'
import { navigate } from '@/lib/url'
import { useApi } from '@/lib/useApi'
import { Async, Empty } from '@/ui/Async'
import { Link } from '@/ui/Link'
import { type Column, Table } from '@/ui/Table'
import { type Behind as BehindData, type MeasureId, type RunRow, type TripRow, measureOf } from './measures'
import styles from './health.module.css'

type Props = { id: MeasureId; day: string; hour: number | undefined; rt: string | undefined }

const BEHIND = 'behind-the-cell'

/** On a narrow screen the list is under the heatmap: bring it up once a cell is picked. */
export function showBehind() {
  const list = document.getElementById(BEHIND)
  if (list && list.getBoundingClientRect().top > window.innerHeight - 160) list.scrollIntoView({ block: 'nearest', behavior: 'smooth' })
}

const isTrip = (row: RunRow | TripRow): row is TripRow => 'trip_id' in row
const runHref = (run: RunId, rt: string) => viewHref('run', { rt, sel: { type: 'run', ...run } })
const hourName = (hour: number) => `${formatServiceTime(hour * 3600)}–${formatServiceTime((hour + 1) * 3600).slice(0, 5)}`

/** `Sat, Dec 19, 23:00–00:00, route 49`. */
export const placeName = (day: string, hour?: number | null, rt?: string) =>
  [formatDay(day), hour === undefined || hour === null ? '' : hourName(hour), rt ? `route ${rt}` : ''].filter(Boolean).join(', ')

/** The run a row is about: for a trip, the one that may have been it. */
const runOf = (row: RunRow | TripRow): { vid: string; stst: number } | null =>
  !isTrip(row) ? row : row.vid !== null ? { vid: row.vid, stst: row.run_stst! } : null

const replayColumn = <T extends RunRow | TripRow>(day: string): Column<T> => ({
  key: 'replay',
  header: '',
  width: '44px',
  render: (row) => {
    const run = runOf(row)
    const href = viewHref('replay', {
      day,
      rt: row.rt,
      sel: run ? { type: 'run', day, vid: run.vid, stst: run.stst } : null,
      params: { t: Math.round(toServiceSeconds(day, row.at)) },
    })
    return (
      <Link href={href} className={styles.replay} title="Replay at that time" aria-label="Replay at that time" onClick={(e) => e.stopPropagation()}>
        <Play size={13} aria-hidden />
      </Link>
    )
  },
})

function runColumns(id: MeasureId, day: string): Column<RunRow>[] {
  const { list, unit } = measureOf(id)
  const figure = unit ? formatNumber : formatDuration
  return [
    { key: 'rt', header: 'Route', width: '68px', render: (r) => r.rt, sort: (r) => r.rt },
    {
      key: 'run',
      header: 'Bus, start',
      width: 'minmax(100px, 1fr)',
      render: (r) => (
        <Link href={runHref({ day, vid: r.vid, stst: r.stst }, r.rt)}>
          {r.vid}, {formatServiceTime(r.stst)}
        </Link>
      ),
      sort: (r) => r.stst,
    },
    ...(list.bad
      ? [
          {
            key: 'bad',
            header: list.bad,
            width: 'minmax(94px, 1fr)',
            align: 'right' as const,
            render: (r: RunRow) => (
              <>
                {figure(r.bad)} {unit && <span className="muted">of {figure(r.of)}</span>}
              </>
            ),
            sort: (r: RunRow) => r.bad,
          },
        ]
      : []),
    ...(list.worst
      ? [
          {
            key: 'worst',
            header: list.worst,
            width: 'minmax(96px, 1fr)',
            align: 'right' as const,
            render: (r: RunRow) => list.worstFormat!(r.worst),
            sort: (r: RunRow) => (r.worst === null ? null : Math.abs(r.worst)),
          },
        ]
      : []),
    replayColumn<RunRow>(day),
  ]
}

function tripColumns(day: string): Column<TripRow>[] {
  return [
    { key: 'rt', header: 'Route', width: '68px', render: (r) => r.rt, sort: (r) => r.rt },
    { key: 'start', header: 'Due', width: '78px', render: (r) => formatServiceTime(r.stst), sort: (r) => r.stst },
    {
      key: 'sign',
      header: 'Did it run?',
      width: 'minmax(176px, 1fr)',
      render: (r) =>
        r.vid ? (
          <>
            Maybe, as{' '}
            <Link href={runHref({ day, vid: r.vid, stst: r.run_stst! }, r.rt)}>
              {r.vid}, {formatServiceTime(r.run_stst!)}
            </Link>
          </>
        ) : r.route_pings === 0 ? (
          'Can’t say: route silent'
        ) : (
          <span title={`${formatNumber(r.route_pings)} pings from the route during it`}>No sign of it</span>
        ),
      sort: (r) => (r.maybe_run ? 2 : r.route_pings === 0 ? 1 : 0),
    },
    replayColumn<TripRow>(day),
  ]
}

function Rows({ data, day }: { data: BehindData; day: string }) {
  const { measure: id } = data
  const runs = useMemo(() => runColumns(id, day), [id, day])
  const trips = useMemo(() => tripColumns(day), [day])
  const rows = data.rows
  if (rows.every(isTrip)) {
    return <Table label="Trips behind this cell" rows={rows} columns={trips} rowKey={(r) => `${r.trip_id}/${r.stst}`} />
  }
  return (
    <Table
      label="Runs behind this cell"
      rows={rows as RunRow[]}
      columns={runs}
      rowKey={(r) => `${r.vid}/${r.stst}/${r.rt}`}
      onRow={(r) => navigate(runHref({ day, vid: r.vid, stst: r.stst }, r.rt))}
    />
  )
}

/** What is behind the chosen cell, or the whole day, worst first. */
export function Behind({ id, day, hour, rt }: Props) {
  const { list } = measureOf(id)
  const result = useApi(json<BehindData>('/api/health/runs', { measure: id, day, hour, rt }))
  const total = result.stale ? undefined : result.data?.total
  const shown = result.data?.rows.length ?? 0
  return (
    <section id={BEHIND} className={`card ${styles.behind}`} aria-label="Behind the cell">
      <header className="card-head">
        <div>
          <h2>{placeName(day, hour, rt)}</h2>
          <p>
            {total === undefined ? ' ' : `${formatNumber(total)} ${list.title}, ${list.order ?? 'worst first'}${shown < total ? ` (${shown} listed)` : ''}`}
          </p>
        </div>
        <Link className="btn" href={viewHref('replay', { day, ...(rt ? { rt } : {}), ...(hour === undefined ? {} : { params: { t: hour * 3600 } }) })}>
          <Play size={14} aria-hidden /> Replay
        </Link>
      </header>
      <div className={styles.behindBody}>
        <Async result={result} label="runs" isEmpty={(d) => d.total === 0} empty={<Empty title="Nothing here">No {list.title} here.</Empty>}>
          {(data) => <Rows data={data} day={day} key={`${data.measure}/${day}/${hour}/${rt}`} />}
        </Async>
      </div>
    </section>
  )
}
