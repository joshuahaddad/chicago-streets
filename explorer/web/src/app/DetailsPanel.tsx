import { ArrowUpRight, X } from 'lucide-react'
import type { ReactNode } from 'react'
import { api } from '@/lib/api'
import { MISSING, formatDelay, formatDistance, formatDuration, formatNumber, formatPercent } from '@/lib/format'
import { type Selection, flagTarget, viewHref } from '@/lib/links'
import { select, useScope } from '@/lib/selection'
import { formatClock, formatDay, formatServiceTime } from '@/lib/time'
import { VERDICTS, verdictStyle } from '@/lib/tokens'
import type { PatternDetails, RunDetails, StopDetails } from '@/lib/types'
import { type ApiResult, useApi } from '@/lib/useApi'
import { Async } from '@/ui/Async'
import { Mark } from '@/ui/Legend'
import { Link } from '@/ui/Link'
import { FlagButton } from './FlagButton'
import { views } from './registry'

type Fact = [name: string, value: ReactNode]

function Facts({ title, facts }: { title: string; facts: Fact[] }) {
  return (
    <section className="facts">
      <h3>{title}</h3>
      <dl>
        {facts.map(([name, value]) => (
          <div key={name}>
            <dt>{name}</dt>
            <dd>{value}</dd>
          </div>
        ))}
      </dl>
    </section>
  )
}

const PatternChips = ({ pids }: { pids: number[] }) => (
  <span className="chips">
    {pids.map((pid) => (
      <button key={pid} type="button" className="chip" onClick={() => select({ type: 'pattern', pid })}>
        {pid}
      </button>
    ))}
  </span>
)

function RunCard({ run, day }: { run: RunDetails; day: string }) {
  const setAside = VERDICTS.flatMap((v) => (v !== 'kept' && run[v] > 0 ? [{ verdict: v, count: run[v] }] : []))
  const kept = run.pings - setAside.reduce((sum, { count }) => sum + count, 0)
  return (
    <>
      <p className="panel-lead">
        Route {run.rts.join(' and ')}
        {run.rtdir && `, ${run.rtdir}`}
        {run.des && ` to ${run.des}`}
      </p>
      <Facts
        title="Trip"
        facts={[
          ['Service day', formatDay(day)],
          ['Scheduled start', formatServiceTime(run.stst)],
          ['Pings from', `${formatClock(run.first_ping)} to ${formatClock(run.last_ping)}`],
          ['First stop', run.first_stop ?? MISSING],
          ['Last stop', run.last_stop ?? MISSING],
          ['Pattern', <PatternChips key="pids" pids={run.pids} />],
          ['Schedule trip', run.trip_id ?? 'not matched'],
        ]}
      />
      <Facts
        title="Labels"
        facts={[
          ['Stops labelled', `${formatNumber(run.stops_labelled)} of ${formatNumber(run.stops_expected)}`],
          ['Withdrawn', formatNumber(run.withdrawn)],
          ['Median delay', formatDelay(run.median_delay_s)],
          ['Longest bracket', formatDuration(run.max_bracket_s)],
        ]}
      />
      <Facts
        title="Pings"
        facts={[
          [
            'Kept',
            <span key="kept" className="fact-mark">
              <Mark {...verdictStyle.kept} /> {formatNumber(kept)} of {formatNumber(run.pings)}
            </span>,
          ],
          ...setAside.map(({ verdict, count }): Fact => [
            verdictStyle[verdict].label,
            <span key={verdict} className="fact-mark" title={verdictStyle[verdict].meaning}>
              <Mark {...verdictStyle[verdict]} /> {formatNumber(count)}
            </span>,
          ]),
          ['Longest gap', formatDuration(run.max_gap_s)],
          ['Farthest off its line', formatDistance(run.max_place_error_ft)],
        ]}
      />
    </>
  )
}

function StopCard({ stop }: { stop: StopDetails }) {
  const { day } = stop
  return (
    <>
      <p className="panel-lead">{stop.stpnm}</p>
      <Facts
        title="Stop"
        facts={[
          ['Routes', stop.routes.join(', ') || MISSING],
          ['Patterns', <PatternChips key="pids" pids={stop.patterns} />],
          ['Place', `${stop.lat.toFixed(5)}, ${stop.lon.toFixed(5)}`],
        ]}
      />
      {day && (
        <Facts
          title={`Labels on ${formatDay(day)}`}
          facts={[
            ['Departures', formatNumber(stop.labels)],
            ['Median delay', formatDelay(stop.median_delay_s)],
            ['Bracket over 120 s', formatPercent(stop.long_bracket_share)],
          ]}
        />
      )}
    </>
  )
}

function PatternCard({ pattern }: { pattern: PatternDetails }) {
  const { day } = pattern
  return (
    <>
      <p className="panel-lead">
        {pattern.routes.length > 0 ? `Route ${pattern.routes.join(' and ')}` : 'No route ran it'}, {pattern.rtdir}
      </p>
      <Facts
        title="Pattern"
        facts={[
          ['First stop', pattern.first_stop ?? MISSING],
          ['Last stop', pattern.last_stop ?? MISSING],
          ['Stops', formatNumber(pattern.stops)],
          ['Length', formatDistance(pattern.ln)],
        ]}
      />
      {day && (
        <Facts
          title={`Runs on ${formatDay(day)}`}
          facts={[
            ['Runs', formatNumber(pattern.runs)],
            ['Median run time', formatDuration(pattern.median_run_time_s)],
            ['Stops with a label', formatPercent(pattern.coverage)],
          ]}
        />
      )}
    </>
  )
}

const OPEN_IN: Record<Selection['type'], string[]> = {
  run: ['run', 'replay', 'timespace', 'compare'],
  stop: ['replay', 'compare'],
  pattern: ['replay', 'timespace', 'compare'],
}

const HEADINGS: Record<Selection['type'], (selection: never) => string> = {
  run: (s: Selection & { type: 'run' }) => `Bus ${s.vid} at ${formatServiceTime(s.stst)}`,
  stop: (s: Selection & { type: 'stop' }) => `Stop ${s.stpid}`,
  pattern: (s: Selection & { type: 'pattern' }) => `Pattern ${s.pid}`,
}

function Flagged({ target }: { target: ReturnType<typeof flagTarget> }) {
  const flags = useApi(api.flags())
  const mine = flags.data?.filter((f) => f.target.type === target.type && f.target.id === target.id) ?? []
  if (mine.length === 0) return null
  return (
    <section className="facts">
      <h3>Flags</h3>
      <ul className="flag-list">
        {mine.map((flag) => (
          <li key={flag.id}>
            <Link href={flag.url}>{flag.kind}</Link>
            {flag.note && <span>{flag.note}</span>}
          </li>
        ))}
      </ul>
    </section>
  )
}

const card = <T,>(result: ApiResult<T>, render: (data: T) => ReactNode) => (
  <Async result={result} label="details">
    {render}
  </Async>
)

export function DetailsPanel({ selection }: { selection: Selection }) {
  const scope = useScope()
  const day = selection.type === 'run' ? selection.day : scope.day
  const run = useApi(selection.type === 'run' ? api.runDetails(selection) : null, { keep: false })
  const stop = useApi(selection.type === 'stop' ? api.stopDetails(selection.stpid, day) : null, { keep: false })
  const pattern = useApi(selection.type === 'pattern' ? api.patternDetails(selection.pid, day) : null, { keep: false })
  const target = flagTarget(selection)

  const where = { ...scope, ...(day ? { day } : {}) }
  if (selection.type === 'run' && run.data) {
    where.rt = run.data.rt
    if (run.data.pids[0] !== undefined) where.pid = run.data.pids[0]
  } else if (selection.type === 'pattern') {
    where.pid = selection.pid
    if (pattern.data?.rt) where.rt = pattern.data.rt
  }

  return (
    <aside className="panel" aria-label="Details">
      <header className="panel-head">
        <h2>{HEADINGS[selection.type](selection as never)}</h2>
        <FlagButton key={`${target.type}:${target.id}`} target={target} />
        <button type="button" className="icon-btn" aria-label="Close details" onClick={() => select(null)}>
          <X size={16} aria-hidden />
        </button>
      </header>
      <div className="panel-body">
        {selection.type === 'run' && card(run, (data) => <RunCard run={data} day={selection.day} />)}
        {selection.type === 'stop' && card(stop, (data) => <StopCard stop={data} />)}
        {selection.type === 'pattern' && card(pattern, (data) => <PatternCard pattern={data} />)}
        <section className="facts">
          <h3>Open in</h3>
          <div className="open-in">
            {OPEN_IN[selection.type].map((id) => {
              const view = views.find((v) => v.id === id)!
              return (
                <Link key={id} className="btn" href={viewHref(id, { ...where, sel: selection })}>
                  {view.label} <ArrowUpRight size={13} aria-hidden />
                </Link>
              )
            })}
          </div>
        </section>
        <Flagged target={target} />
      </div>
    </aside>
  )
}
