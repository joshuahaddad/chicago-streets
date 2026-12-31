import { api, arrow, json } from '@/lib/api'
import { useDay, useScope, useSelection } from '@/lib/selection'
import { useApi } from '@/lib/useApi'
import { Async, Empty, ErrorState, Loading } from '@/ui/Async'
import { View } from '@/ui/View'
import { Picker } from './Picker'
import { Strings } from './Strings'
import type { Hole, PatternInfo } from './model'

export default function Timespace() {
  const day = useDay()
  const { rt, pid } = useScope()
  const selection = useSelection()
  const chosen = pid ?? (selection?.type === 'pattern' ? selection.pid : undefined)
  return chosen ? <Pattern key={`${day}/${rt}/${chosen}`} day={day} rt={rt} pid={chosen} /> : <Picker day={day} rt={rt} />
}

function Pattern({ day, rt, pid }: { day: string; rt: string | undefined; pid: number }) {
  const at = `/api/timespace/${day}/${pid}`
  const info = useApi(json<PatternInfo>(`${at}/stops`, { rt }))
  const pings = useApi(arrow(`${at}/pings`, { rt }))
  const departures = useApi(arrow(`${at}/departures`, { rt }))
  const timetable = useApi(arrow(`${at}/timetable`, { rt }))
  const holes = useApi(json<Hole[]>(`/api/timespace/${day}/holes`))
  const stored = useApi(info.error ? api.pattern(pid) : null)
  const all = [info, pings, departures, timetable, holes]

  if (info.error && stored.data) {
    return (
      <Empty title={`Pattern ${pid} didn’t run on route ${rt ?? 'any'} that day`}>
        It is a {stored.data.rtdir.toLowerCase()} pattern. Pick another day, or clear the pattern to see what ran.
      </Empty>
    )
  }
  const failed = all.find((result) => result.error)
  if (failed) return <ErrorState error={failed.error!} onRetry={failed.reload} />
  if (!info.data || !pings.data || !departures.data || !timetable.data || !holes.data) return <Loading label="Loading runs" />
  return (
    <Async result={pings} isEmpty={(table) => table.numRows === 0} empty={<View><Empty title="No pings on this pattern" /></View>}>
      {(table) => (
        <Strings
          day={day}
          info={info.data!}
          pings={table}
          departures={departures.data!}
          timetable={timetable.data!}
          holes={holes.data!}
        />
      )}
    </Async>
  )
}
