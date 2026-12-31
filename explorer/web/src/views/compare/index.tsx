import { useEffect } from 'react'
import { json } from '@/lib/api'
import { useScope, useSelection } from '@/lib/selection'
import { useApi } from '@/lib/useApi'
import { useUrlState } from '@/lib/useUrlState'
import { Async, Empty } from '@/ui/Async'
import { View } from '@/ui/View'
import { Segmented } from '@/ui/controls'
import { BusMode } from './BusMode'
import { PatternMode } from './PatternMode'
import { PatternPicker } from './PatternPicker'
import { StopMode } from './StopMode'
import { TripMode } from './TripMode'
import type { CompareDay } from './days'
import { params } from './params'

const MODES = [
  { value: 'pattern', label: 'Pattern' },
  { value: 'trip', label: 'Trip' },
  { value: 'stop', label: 'Stop' },
  { value: 'bus', label: 'Bus' },
] as const

const FIRST = { run: 'trip', stop: 'stop', pattern: 'pattern' } as const

export default function Compare() {
  const [state, set] = useUrlState(params)
  const selection = useSelection()
  const { rt, pid } = useScope()
  const days = useApi(json<CompareDay[]>('/api/compare/days', {}, 60_000))
  const by = state.by ?? (selection ? FIRST[selection.type] : 'pattern')

  useEffect(() => {
    if (!state.by) set({ by }, { replace: true })
  }, [state.by, by, set])

  const modes = <Segmented label="Compare the same" options={MODES} value={by} onChange={(next) => set({ by: next })} />
  const chosen = pid ?? (selection?.type === 'pattern' ? selection.pid : undefined)
  return (
    <Async
      result={days}
      label="days"
      isEmpty={(all) => all.length === 0}
      empty={
        <View>
          <Empty title="No days yet">Export some finished service days, and they can be compared here.</Empty>
        </View>
      }
    >
      {(all) => {
        if (by === 'bus') return <BusMode days={all} modes={modes} />
        if (by === 'stop' && (chosen || state.stop || selection?.type === 'stop')) return <StopMode days={all} modes={modes} rt={rt} pid={chosen} />
        if (!chosen) return <PatternPicker rt={rt} modes={modes} />
        if (by === 'trip') return <TripMode key={`${rt}/${chosen}`} days={all} modes={modes} rt={rt} pid={chosen} />
        return <PatternMode key={`${rt}/${chosen}`} days={all} modes={modes} rt={rt} pid={chosen} />
      }}
    </Async>
  )
}
