import type { ReactNode } from 'react'
import { json } from '@/lib/api'
import { formatDistance, formatNumber } from '@/lib/format'
import { setScope } from '@/lib/selection'
import { formatDay } from '@/lib/time'
import { useApi } from '@/lib/useApi'
import { Async, Empty } from '@/ui/Async'
import { type Column, Table } from '@/ui/Table'
import { View } from '@/ui/View'

type Row = { rt: string; pid: number; runs: number; days: number; last_day: string; rtdir: string; ln: number; first_stop: string; last_stop: string }

const columns: Column<Row>[] = [
  { key: 'rt', header: 'Route', width: '72px', render: (r) => r.rt, sort: (r) => r.rt },
  { key: 'pid', header: 'Pattern', width: '72px', render: (r) => r.pid, sort: (r) => r.pid },
  { key: 'dir', header: 'Direction', width: '100px', render: (r) => r.rtdir, sort: (r) => r.rtdir },
  { key: 'way', header: 'From, to', width: 'minmax(220px, 1fr)', render: (r) => `${r.first_stop} → ${r.last_stop}` },
  { key: 'ln', header: 'Length', align: 'right', width: '80px', render: (r) => formatDistance(r.ln), sort: (r) => r.ln },
  { key: 'runs', header: 'Runs', align: 'right', width: '80px', render: (r) => formatNumber(r.runs), sort: (r) => r.runs },
  { key: 'days', header: 'Days', align: 'right', width: '70px', render: (r) => formatNumber(r.days), sort: (r) => r.days },
  { key: 'last', header: 'Last ran', align: 'right', width: '110px', render: (r) => formatDay(r.last_day), sort: (r) => r.last_day },
]

export function PatternPicker({ rt, modes }: { rt: string | undefined; modes: ReactNode }) {
  const found = useApi(json<Row[]>('/api/compare/patterns', { rt }))
  return (
    <View
      toolbar={
        <>
          {modes}
          <span className="muted">
            <b>Pick a pattern{rt ? ` of route ${rt}` : ''}</b> to see it on every day. Most runs first.
          </span>
        </>
      }
    >
      <Async result={found} label="patterns" isEmpty={(rows) => rows.length === 0} empty={<Empty title="Nothing ran" />}>
        {(rows) => (
          <Table label="Patterns" rows={rows} columns={columns} rowKey={(r) => `${r.rt}/${r.pid}`} onRow={(r) => setScope({ rt: r.rt, pid: r.pid })} />
        )}
      </Async>
    </View>
  )
}
