import { json } from '@/lib/api'
import { formatDistance, formatDuration, formatNumber, formatPercent } from '@/lib/format'
import { setScope } from '@/lib/selection'
import { formatDay } from '@/lib/time'
import { useApi } from '@/lib/useApi'
import { Async, Empty } from '@/ui/Async'
import { type Column, Table } from '@/ui/Table'
import { View } from '@/ui/View'

type Row = {
  rt: string
  pid: number
  runs: number
  first_stop: string
  last_stop: string
  stops: number
  rtdir: string
  ln: number
  median_s: number | null
  bunched: number | null
  longest_s: number | null
  missing: number
}

const columns: Column<Row>[] = [
  { key: 'rt', header: 'Route', width: '72px', render: (r) => r.rt, sort: (r) => r.rt },
  { key: 'pid', header: 'Pattern', width: '72px', render: (r) => r.pid, sort: (r) => r.pid },
  { key: 'dir', header: 'Direction', width: '100px', render: (r) => r.rtdir, sort: (r) => r.rtdir },
  {
    key: 'way',
    header: 'From, to',
    width: 'minmax(220px, 1fr)',
    render: (r) => (
      <span title={`${r.first_stop} to ${r.last_stop}`}>
        {r.first_stop} → {r.last_stop}
      </span>
    ),
  },
  { key: 'ln', header: 'Length', align: 'right', width: '80px', render: (r) => formatDistance(r.ln), sort: (r) => r.ln },
  { key: 'runs', header: 'Runs', align: 'right', width: '70px', render: (r) => formatNumber(r.runs), sort: (r) => r.runs },
  {
    key: 'median',
    header: 'Bus every',
    align: 'right',
    width: '110px',
    render: (r) => formatDuration(r.median_s && Math.round(r.median_s / 30) * 30),
    sort: (r) => r.median_s,
  },
  { key: 'bunched', header: 'Bunched', align: 'right', width: '88px', render: (r) => formatPercent(r.bunched), sort: (r) => r.bunched },
  {
    key: 'longest',
    header: 'Longest gap',
    align: 'right',
    width: '110px',
    render: (r) => formatDuration(r.longest_s && Math.round(r.longest_s / 60) * 60),
    sort: (r) => r.longest_s,
  },
  { key: 'missing', header: 'No run', align: 'right', width: '80px', render: (r) => formatNumber(r.missing), sort: (r) => r.missing },
]

/** Without a pattern: the day's, busiest first, with what makes one worth opening. */
export function Picker({ day, rt }: { day: string; rt: string | undefined }) {
  const found = useApi(json<Row[]>(`/api/timespace/${day}/patterns`, { rt }))
  return (
    <View
      toolbar={
        <span className="muted">
          <b>Pick a pattern{rt ? ` of route ${rt}` : ''}.</b> Busiest first on {formatDay(day)}. “Bus every”, “Bunched” (within
          60 s of the bus ahead) and “Longest gap” are for all of the route’s buses at the stop halfway along. “No run” counts
          scheduled trips no run was matched to, which isn’t the same as cancelled.
        </span>
      }
    >
      <Async result={found} label="patterns" isEmpty={(rows) => rows.length === 0} empty={<Empty title="Nothing ran that day" />}>
        {(rows) => (
          <Table
            label="Patterns"
            rows={rows}
            columns={columns}
            rowKey={(r) => `${r.rt}/${r.pid}`}
            onRow={(r) => setScope({ rt: r.rt, pid: r.pid })}
          />
        )}
      </Async>
    </View>
  )
}
