import { type PointerEvent, memo, useEffect, useMemo, useRef } from 'react'
import { MISSING, formatDelay, formatDuration } from '@/lib/format'
import { formatClock } from '@/lib/time'
import { bracketColor, delayColor } from '@/lib/tokens'
import { Mark } from '@/ui/Legend'
import { type Column, Table } from '@/ui/Table'
import { type Stop, isLabelled, stopKey } from './model'
import styles from './run.module.css'

const clock = (at: number | null) => (at === null ? MISSING : formatClock(at, { withSeconds: true }))

/** A withdrawn label's numbers are struck through: they no longer count. */
const Value = ({ stop, children }: { stop: Stop; children: string }) =>
  stop.withdrawn ? <s className="muted">{children}</s> : children

const columns: Column<Stop>[] = [
  {
    key: 'stop',
    header: 'Stop',
    width: 'minmax(max(100px, 40cqw - 403px), 1fr)',
    render: (s) => (
      <span data-stop={stopKey(s)} title={`Stop ${s.stpid}, ${s.seq} on pattern ${s.pid}`} className={isLabelled(s) ? undefined : 'muted'}>
        {s.stpnm}
        {s.visit > 1 && ` (visit ${s.visit})`}
      </span>
    ),
  },
  { key: 'scheduled', header: 'Due', width: '64px', align: 'right', render: (s) => clock(s.scheduled_at) },
  { key: 'arrived', header: 'Arrived', width: '64px', align: 'right', render: (s) => <Value stop={s}>{clock(s.arrived_at)}</Value> },
  {
    key: 'departed',
    header: 'Departed',
    width: '68px',
    align: 'right',
    render: (s) =>
      s.departed_at === null ? <span className="muted">no label</span> : <Value stop={s}>{clock(s.departed_at)}</Value>,
  },
  {
    key: 'delay',
    header: 'Delay',
    width: '102px',
    align: 'right',
    render: (s) =>
      s.withdrawn ? (
        <span title={`Withdrawn at ${clock(s.known_at)}`}>withdrawn</span>
      ) : (
        <span className="fact-mark">
          {s.delay_s !== null && <Mark color={delayColor(s.delay_s)} size={10} />} {formatDelay(s.delay_s)}
        </span>
      ),
  },
  {
    key: 'bracket',
    header: 'Bracket',
    width: '88px',
    align: 'right',
    render: (s) => (
      <span className="fact-mark">
        {s.bracket_s !== null && <Mark color={bracketColor(s.bracket_s)} size={10} />} {formatDuration(s.bracket_s)}
      </span>
    ),
  },
  { key: 'gap', header: 'Pattern gap', width: '88px', align: 'right', render: (s) => formatDuration(s.pattern_gap_s) },
  { key: 'backfilled', header: 'Backfilled', width: '82px', render: (s) => (s.pattern_backfilled ? 'yes' : '') },
]

type Props = { stops: Stop[]; pinned: Stop | undefined; onPin: (stop: Stop | undefined) => void; onPoint: (stop: Stop | undefined) => void }

/** Every stop of the run in the order it was passed. Pointing at a row marks the stop on the chart and the map. */
export const StopTable = memo(function StopTable({ stops, pinned, onPin, onPoint }: Props) {
  const root = useRef<HTMLDivElement>(null)
  const byKey = useMemo(() => new Map(stops.map((s) => [stopKey(s), s])), [stops])
  const pinnedKey = pinned && stopKey(pinned)

  useEffect(() => {
    const table = root.current?.querySelector('.table')
    const row = table?.querySelector<HTMLElement>('.table-row')?.offsetHeight
    if (!table || !row || !pinnedKey) return
    const top = stops.findIndex((s) => stopKey(s) === pinnedKey) * row
    if (top < table.scrollTop || top + 2 * row > table.scrollTop + table.clientHeight) table.scrollTop = top - table.clientHeight / 2 + row
  }, [pinnedKey, stops])

  const point = (event: PointerEvent) => {
    const key = (event.target as HTMLElement).closest('.table-row')?.querySelector<HTMLElement>('[data-stop]')?.dataset.stop
    onPoint(key === undefined ? undefined : byKey.get(key))
  }
  return (
    <div ref={root} className={styles.list} onPointerOver={point} onPointerLeave={() => onPoint(undefined)}>
      <Table
        label="Stops"
        rows={stops}
        columns={columns}
        rowKey={stopKey}
        selected={pinnedKey}
        onRow={(stop) => onPin(stopKey(stop) === pinnedKey ? undefined : stop)}
      />
    </div>
  )
})
