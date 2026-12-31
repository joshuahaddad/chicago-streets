import { ChevronLeft, ChevronRight, CircleAlert } from 'lucide-react'
import { useEffect, useMemo, useState } from 'react'
import { api } from '@/lib/api'
import { formatCompact, formatDistance } from '@/lib/format'
import { fetchQuery } from '@/lib/query'
import { setScope, useScope } from '@/lib/selection'
import { formatDay } from '@/lib/time'
import type { Pattern } from '@/lib/types'
import { type ApiResult, useApi } from '@/lib/useApi'
import { Combobox } from '@/ui/Combobox'
import { FlagButton } from './FlagButton'
import type { RegisteredView } from './registry'

const messageOf = (result: ApiResult<unknown>) =>
  result.error ? result.error.message : result.data === undefined && result.status === 'loading' ? 'Loading…' : undefined

/** The patterns of a route, which name its pids, busiest first. One that fails is only left unnamed. */
function usePatterns(pids: number[] | undefined): Map<number, Pattern> {
  const [patterns, setPatterns] = useState(new Map<number, Pattern>())
  useEffect(() => {
    if (!pids) return
    const abort = new AbortController()
    for (const pid of pids) {
      fetchQuery(api.pattern(pid), abort.signal).then(
        (pattern) => setPatterns((known) => new Map(known).set(pid, pattern)),
        () => undefined,
      )
    }
    return () => abort.abort()
  }, [pids])
  return patterns
}

function DayPicker({ day }: { day: string | undefined }) {
  const days = useApi(api.days())
  const at = days.data?.findIndex((d) => d.day === day) ?? -1
  const older = at >= 0 ? days.data?.[at + 1]?.day : undefined
  const newer = at > 0 ? days.data?.[at - 1]?.day : undefined
  const current = days.data?.[at]
  return (
    <>
      <div className="day-picker">
        <button type="button" className="icon-btn" aria-label="Day before" disabled={!older} onClick={() => setScope({ day: older })}>
          <ChevronLeft size={16} aria-hidden />
        </button>
        <Combobox
          label="Day"
          placeholder="Pick a day"
          value={day}
          options={(days.data ?? []).map((d) => ({
            value: d.day,
            label: formatDay(d.day),
            note: d.checks_ok ? `${formatCompact(d.runs)} runs` : 'checks failed',
          }))}
          onChange={(next) => setScope({ day: next })}
          message={messageOf(days)}
        />
        <button type="button" className="icon-btn" aria-label="Day after" disabled={!newer} onClick={() => setScope({ day: newer })}>
          <ChevronRight size={16} aria-hidden />
        </button>
      </div>
      {current && !current.checks_ok && (
        <span className="day-warning">
          <CircleAlert size={14} aria-hidden /> Export checks failed
        </span>
      )}
    </>
  )
}

function RoutePickers({ day, rt, pid, withPattern }: { day: string | undefined; rt: string | undefined; pid: number | undefined; withPattern: boolean }) {
  const days = useApi(day ? null : api.days())
  const from = day ?? days.data?.[0]?.day
  const routes = useApi(from ? api.routes(from) : null)
  const pids = useMemo(() => routes.data?.find((r) => r.rt === rt)?.pids, [routes.data, rt])
  const patterns = usePatterns(withPattern ? pids : undefined)
  return (
    <>
      <Combobox
        label="Route"
        placeholder="All routes"
        clearable
        value={rt}
        options={(routes.data ?? []).map((r) => ({ value: r.rt, label: r.rt, note: `${formatCompact(r.runs)} runs` }))}
        onChange={(next) => setScope({ rt: next })}
        message={messageOf(routes)}
      />
      {withPattern && (
        <Combobox
          label="Pattern"
          placeholder={rt ? 'All patterns' : 'Pick a route first'}
          clearable
          disabled={!rt && pid === undefined}
          value={pid}
          options={(pids ?? []).map((id) => {
            const pattern = patterns.get(id)
            const last = pattern?.points.findLast((point) => point.typ === 'S')
            return {
              value: id,
              label: pattern ? `${id} ${pattern.rtdir}` : String(id),
              ...(pattern ? { note: `to ${last?.stpnm ?? 'an unnamed stop'}, ${formatDistance(pattern.ln)}` } : {}),
            }
          })}
          onChange={(next) => setScope({ pid: next })}
        />
      )}
    </>
  )
}

export function ContextBar({ view }: { view: RegisteredView | undefined }) {
  const { day, rt, pid } = useScope()
  const scope = view?.scope ?? []
  return (
    <header className="context">
      <h1>{view?.label ?? 'Explorer'}</h1>
      {scope.includes('day') && <DayPicker day={day} />}
      {scope.includes('rt') && (
        <RoutePickers day={scope.includes('day') ? day : undefined} rt={rt} pid={pid} withPattern={scope.includes('pid')} />
      )}
      <span className="spacer" />
      {view && <FlagButton target={{ type: 'other', id: view.id }} label="Flag view" />}
    </header>
  )
}
