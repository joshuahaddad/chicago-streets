import { useMemo } from 'react'
import { arrow } from '@/lib/api'
import { type Table as ArrowTable, numbers, strings } from '@/lib/arrow'
import { MISSING, formatDelay, formatDistance, formatDuration, formatNumber, formatPercent } from '@/lib/format'
import { useDay, useScope } from '@/lib/selection'
import { formatServiceTime } from '@/lib/time'
import { type Verdict, bracketColor, delayColor, verdictStyle } from '@/lib/tokens'
import { navigate } from '@/lib/url'
import { useApi } from '@/lib/useApi'
import { useUrlState } from '@/lib/useUrlState'
import { Async, Empty } from '@/ui/Async'
import { Mark } from '@/ui/Legend'
import { type Column, Table } from '@/ui/Table'
import { View } from '@/ui/View'
import { Segmented } from '@/ui/controls'
import { finderParams, runHref } from './params'
import styles from './run.module.css'

const DROPPED = ['off_start', 'stale', 'backward', 'too_fast', 'no_pattern'] as const satisfies Verdict[]

const NUMBERS = [
  'stst', 'pings', 'dropped', 'before_start', ...DROPPED, 'patterns', 'stops_expected', 'stops_labelled', 'withdrawn',
  'max_bracket_s', 'max_gap_s', 'max_place_error_ft', 'median_delay_s',
] as const // prettier-ignore
const TEXTS = ['rt', 'vid', 'des', 'pids'] as const

type Found = { [K in (typeof NUMBERS)[number]]: number } & { [K in (typeof TEXTS)[number]]: string } & { coverage: number }

function rowsOf(table: ArrowTable): Found[] {
  const nums = NUMBERS.map((name) => [name, numbers(table, name)] as const)
  const texts = TEXTS.map((name) => [name, strings(table, name)] as const)
  return Array.from({ length: table.numRows }, (_, i) => {
    const row = Object.fromEntries([...nums.map(([n, v]) => [n, v[i]]), ...texts.map(([n, v]) => [n, v[i] ?? ''])]) as Found
    row.coverage = row.stops_labelled / row.stops_expected
    return row
  })
}

const ONLY = {
  all: { label: 'All', test: () => true },
  patterns: { label: 'Changed pattern', test: (r: Found) => r.patterns > 1 },
  one: { label: 'One ping', test: (r: Found) => r.pings === 1 },
  unlabelled: { label: 'No label', test: (r: Found) => r.stops_labelled === 0 },
  withdrawn: { label: 'Withdrawn', test: (r: Found) => r.withdrawn > 0 },
  late: { label: 'After midnight', test: (r: Found) => r.stst >= 86_400 },
} as const

const right = { align: 'right' } as const

const columns: Column<Found>[] = [
  { key: 'stst', header: 'Trip', width: '72px', render: (r) => formatServiceTime(r.stst), sort: (r) => r.stst },
  { key: 'rt', header: 'Route', width: '62px', render: (r) => r.rt, sort: (r) => r.rt },
  { key: 'vid', header: 'Bus', width: '52px', render: (r) => r.vid, sort: (r) => r.vid },
  { key: 'des', header: 'To', width: 'minmax(90px, 1fr)', render: (r) => r.des || MISSING, sort: (r) => r.des },
  { key: 'pids', header: 'Pattern', width: '82px', render: (r) => r.pids, sort: (r) => r.pids },
  { key: 'pings', header: 'Pings', width: '62px', ...right, render: (r) => formatNumber(r.pings), sort: (r) => r.pings },
  {
    key: 'dropped',
    header: 'Set aside',
    width: 'minmax(90px, 0.7fr)',
    ...right,
    render: (r) => (
      <span className="fact-mark">
        {DROPPED.filter((v) => r[v] > 0).map((v) => (
          <span key={v} className="fact-mark" title={verdictStyle[v].label}>
            <Mark {...verdictStyle[v]} size={11} />
            {r[v]}
          </span>
        ))}
        {r.dropped === 0 && '0'}
      </span>
    ),
    sort: (r) => r.dropped,
  },
  {
    key: 'bracket',
    header: 'Bracket',
    width: '106px',
    ...right,
    render: (r) => (
      <span className="fact-mark">
        {!Number.isNaN(r.max_bracket_s) && <Mark color={bracketColor(r.max_bracket_s)} size={10} />}
        {formatDuration(r.max_bracket_s)}
      </span>
    ),
    sort: (r) => r.max_bracket_s,
  },
  { key: 'gap', header: 'Silence', width: '90px', ...right, render: (r) => formatDuration(r.max_gap_s), sort: (r) => r.max_gap_s },
  {
    key: 'off',
    header: 'Off line',
    width: '78px',
    ...right,
    render: (r) => formatDistance(r.max_place_error_ft),
    sort: (r) => r.max_place_error_ft,
  },
  {
    key: 'coverage',
    header: 'Labelled',
    width: '84px',
    ...right,
    render: (r) => <span title={`${r.stops_labelled} of ${formatNumber(r.stops_expected)} stops`}>{formatPercent(r.coverage, 0)}</span>,
    sort: (r) => r.coverage,
  },
  { key: 'withdrawn', header: 'Withdrawn', width: '88px', ...right, render: (r) => formatNumber(r.withdrawn), sort: (r) => r.withdrawn },
  {
    key: 'delay',
    header: 'Delay',
    width: '106px',
    ...right,
    render: (r) => (
      <span className="fact-mark">
        {!Number.isNaN(r.median_delay_s) && <Mark color={delayColor(r.median_delay_s)} size={10} />}
        {formatDelay(r.median_delay_s)}
      </span>
    ),
    sort: (r) => r.median_delay_s,
  },
]

function FoundRuns({ table }: { table: ArrowTable }) {
  const day = useDay()
  const { rt } = useScope()
  const [{ only, by, asc }, set] = useUrlState(finderParams)
  const rows = useMemo(() => rowsOf(table), [table])
  const kinds = useMemo(
    () => (Object.keys(ONLY) as (keyof typeof ONLY)[]).map((value) => ({ value, count: rows.filter(ONLY[value].test).length })),
    [rows],
  )
  const shown = useMemo(() => rows.filter(ONLY[only].test), [rows, only])
  return (
    <div className={`${styles.finder} ${styles.tight}`}>
      <div className={styles.finderHead}>
        <Segmented
          label="Which runs"
          value={only}
          options={kinds.map(({ value, count }) => ({
            value,
            label: (
              <>
                {ONLY[value].label} <span className="muted num">{formatNumber(count)}</span>
              </>
            ),
          }))}
          onChange={(next) => set({ only: next })}
        />
        <p className="muted">
          {rt ? '' : 'Every route. Pick one above to narrow it. '}Sort by a column to bring the suspicious runs up. Bracket, silence and off line
          are a run’s worst, and delay is its median.
        </p>
      </div>
      {shown.length === 0 ? (
        <Empty title="No such runs">Nothing on this day and route matches.</Empty>
      ) : (
        <Table
          label="Runs"
          rows={shown}
          columns={columns}
          rowKey={(r) => `${r.vid}/${r.stst}`}
          sort={{ key: by, desc: !asc }}
          onSort={(next) => set({ by: next.key, asc: !next.desc }, { replace: true })}
          onRow={(r) => navigate(runHref({ day, vid: r.vid, stst: r.stst }, r.rt))}
        />
      )}
    </div>
  )
}

/** The runs of a day, a route or a pattern, by what makes one worth a look. */
export function Finder() {
  const day = useDay()
  const { rt, pid } = useScope()
  const found = useApi(arrow('/api/run/find', { day, rt, pid }))
  return (
    <View>
      <Async result={found} label="runs" isEmpty={(t) => t.numRows === 0} empty={<Empty title="No runs">Nothing ran on this route that day.</Empty>}>
        {(table) => <FoundRuns table={table} />}
      </Async>
    </View>
  )
}
