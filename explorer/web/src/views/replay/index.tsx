import { ChevronLeft, ChevronRight, X } from 'lucide-react'
import { useCallback, useEffect, useMemo, useState } from 'react'
import { api } from '@/lib/api'
import { formatCompact, formatNumber } from '@/lib/format'
import { formatSelection } from '@/lib/links'
import { defineParams, p, toSearch, writeParams } from '@/lib/params'
import type { Domain } from '@/lib/scale'
import { select, useDay, useScope, useSelection } from '@/lib/selection'
import { delaySteps, ink, speedSteps } from '@/lib/tokens'
import type { RunId } from '@/lib/types'
import { getLocation, navigate } from '@/lib/url'
import { useApi } from '@/lib/useApi'
import { useUrlState } from '@/lib/useUrlState'
import { Empty, ErrorState, Loading } from '@/ui/Async'
import { Combobox } from '@/ui/Combobox'
import { Legend, VerdictLegend } from '@/ui/Legend'
import { View } from '@/ui/View'
import { Segmented } from '@/ui/controls'
import { clock } from './clock.ts'
import { type Far, type Scope, isWholeCity, lineSetOf, replayApi } from './data.ts'
import { type Bus, type ColorBy, UNKNOWN_COLOR } from './frame.ts'
import { OFF_LINE_COLOR } from './layers.ts'
import { Stage } from './Stage.tsx'
import { Timeline } from './Timeline.tsx'
import { Transport, togglePlay } from './Transport.tsx'
import { useClockInUrl, usePings, usePlayback, useRun } from './useReplay.ts'
import styles from './replay.module.css'

const params = defineParams({
  t: p.num(),
  color: p.oneOf(['delay', 'speed', 'verdict'], 'delay'),
  more: p.list(),
  speed: p.num(60),
  follow: p.bool(),
  cam: p.camera(),
})

const COLORS: { value: ColorBy; label: string }[] = [
  { value: 'delay', label: 'Delay' },
  { value: 'speed', label: 'Speed' },
  { value: 'verdict', label: 'Verdict' },
]
const NUDGE_S = 30
const LEAP_S = 600
/** Close enough to see the street, and wide enough for a mile. */
const FAR_ZOOM = 12.8

/** Space plays, arrows step by a ping, and shift with an arrow leaps ten minutes. */
function useKeys(domain: Domain | undefined) {
  useEffect(() => {
    if (!domain) return
    let tabbed = false
    const onPointer = () => {
      tabbed = false
    }
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Tab') tabbed = true
      const target = event.target as HTMLElement
      if (event.metaKey || event.ctrlKey || event.altKey || target.closest('input, textarea, [role="listbox"], [role="application"]')) return
      const way = { ArrowRight: 1, ArrowLeft: -1 }[event.key]
      if (event.key === ' ') {
        // A button reached by Tab keeps its space bar. One that was clicked doesn't.
        if (tabbed && target.closest('button, a')) return
        togglePlay(domain)
      } else if (way) {
        const to = clock.get().s + way * (event.shiftKey ? LEAP_S : NUDGE_S)
        clock.set({ s: Math.min(domain[1], Math.max(domain[0], Math.round(to))) })
      } else return
      event.preventDefault()
      event.stopPropagation()
    }
    // Before the map, which pans on the arrow keys once it has been clicked.
    window.addEventListener('keydown', onKey, true)
    window.addEventListener('pointerdown', onPointer, true)
    return () => {
      window.removeEventListener('keydown', onKey, true)
      window.removeEventListener('pointerdown', onPointer, true)
    }
  }, [domain])
}

function MoreRoutes({ day, rt, more, onChange }: { day: string; rt: string; more: string[]; onChange: (more: string[]) => void }) {
  const routes = useApi(api.routes(day))
  const left = (routes.data ?? []).filter((r) => r.rt !== rt && !more.includes(r.rt))
  return (
    <div className={styles.more}>
      <Combobox
        label="Add a route"
        placeholder=""
        value={undefined}
        options={left.map((r) => ({ value: r.rt, label: r.rt, note: `${formatCompact(r.runs)} runs` }))}
        onChange={(next) => next && onChange([...more, next])}
      />
      {more.map((extra) => (
        <button key={extra} type="button" className="chip" aria-label={`Remove route ${extra}`} onClick={() => onChange(more.filter((r) => r !== extra))}>
          {extra} <X size={12} aria-hidden />
        </button>
      ))}
    </div>
  )
}

/** Steps through the runs with a kept ping far off its line, in time, from the playhead. */
function FarOff({ found, chosen, onGo }: { found: Far[]; chosen: RunId | undefined; onGo: (far: Far) => void }) {
  const at = found.findIndex((d) => d.vid === chosen?.vid && d.stst === chosen.stst)
  const step = (way: 1 | -1) => {
    const { s } = clock.get()
    const next = at >= 0 ? found[at + way] : way > 0 ? (found.find((d) => d.s > s) ?? found[0]) : (found.findLast((d) => d.s < s) ?? found.at(-1))
    if (next) onGo(next)
  }
  return (
    <div className={styles.far} title="The labeller used these pings, though each is over 1,500 ft from where its own pdist puts it">
      <span>
        {at >= 0 ? `${at + 1} of ` : ''}
        {formatNumber(found.length)} {found.length === 1 ? 'run' : 'runs'} kept a ping far off its line
      </span>
      <button type="button" className="icon-btn" aria-label="Previous run far off its line" disabled={found.length === 0 || at === 0} onClick={() => step(-1)}>
        <ChevronLeft size={16} aria-hidden />
      </button>
      <button type="button" className="icon-btn" aria-label="Next run far off its line" disabled={found.length === 0 || at === found.length - 1} onClick={() => step(1)}>
        <ChevronRight size={16} aria-hidden />
      </button>
    </div>
  )
}

const quiet = { label: 'silent 2+ min', color: ink.muted, shape: 'ring', title: 'No ping for over 2 minutes. It is drawn where it was last heard.' } as const
const offLine = { label: 'to where its pdist puts it', color: OFF_LINE_COLOR, shape: 'line', title: 'Over 500 ft from there' } as const
const unknown = { label: 'unknown', color: UNKNOWN_COLOR, shape: 'circle' } as const

function MapLegend({ color }: { color: ColorBy }) {
  return (
    <div className={styles.legend}>
      {color === 'verdict' ? <VerdictLegend /> : <Legend title={color === 'delay' ? 'Delay' : 'Speed'} items={[...(color === 'delay' ? delaySteps : speedSteps), unknown]} />}
      <Legend items={[quiet, offLine]} />
    </div>
  )
}

export default function Replay() {
  const day = useDay()
  const { rt, pid } = useScope()
  const selection = useSelection()
  const [{ t, color, more, speed, follow, cam }, set] = useUrlState(params)

  const extra = more.join(',')
  const scope = useMemo<Scope>(
    () => ({ ...(rt ? { rt: extra && pid === undefined ? `${rt},${extra}` : rt } : {}), pid }),
    [rt, pid, extra],
  )
  const counts = useApi(replayApi.timeline(day, scope))
  const far = useApi(replayApi.far(day, scope))
  const lineTable = useApi(replayApi.lines(day, scope))
  const lines = useMemo(() => (lineTable.data && !lineTable.stale ? lineSetOf(lineTable.data) : undefined), [lineTable.data, lineTable.stale])

  const id = useMemo(() => (selection?.type === 'run' && selection.day === day ? selection : undefined), [selection, day])
  const run = useRun(id)
  const stop = selection?.type === 'stop' ? selection.stpid : undefined

  const domain = useMemo<Domain | undefined>(() => (counts.data ? [counts.data.from, counts.data.to] : undefined), [counts.data])
  useClockInUrl(t, run?.from, useCallback((s) => set({ t: s }, { replace: true }), [set]))
  useKeys(domain)
  const { chunk, error, reload } = usePings(day, scope, lines)
  usePlayback(speed, chunk !== undefined, domain)

  // The time goes to the URL first: without one, a newly chosen run would start the clock at its own start.
  const openRun = useCallback(
    (bus: Bus, s: number) => {
      set({ t: Math.round(s) }, { replace: true })
      select({ type: 'run', day, vid: bus.vid, stst: bus.stst })
    },
    [set, day],
  )

  const goTo = useCallback(
    (d: Far) => {
      // One step, so that the back button returns to the last run at its own time.
      const { path, search } = getLocation()
      const query = new URLSearchParams(writeParams(params, search, { t: d.s, cam: [d.lon, d.lat, FAR_ZOOM], follow: false }))
      query.set('sel', formatSelection({ type: 'run', day, vid: d.vid, stst: d.stst }))
      navigate(path + toSearch(query))
    },
    [day],
  )

  // A link to a run opens on it. Choosing one here leaves the map where it is.
  const [arrived] = useState(selection?.type === 'run' && !rt)
  const fit = (arrived && isWholeCity(scope) && run?.lines.bounds) || lines?.bounds

  const failed = counts.error ?? lineTable.error ?? error
  if (failed) return <ErrorState error={failed} onRetry={counts.error ? counts.reload : lineTable.error ? lineTable.reload : reload} />
  if (!counts.data || !domain) return <Loading label="Loading the day" />
  const nothing = !counts.stale && counts.data.reporting.every((n) => n === 0)

  return (
    <View
      toolbar={
        <>
          <Segmented label="Colour buses by" options={COLORS} value={color} onChange={(next) => set({ color: next })} />
          {rt && pid === undefined && <MoreRoutes day={day} rt={rt} more={more} onChange={(next) => set({ more: next })} />}
          {far.data && !far.stale && <FarOff found={far.data} chosen={id} onGo={goTo} />}
          <span className={`muted ${styles.hint}`}>Space plays, arrows 30 s, with shift 10 min</span>
        </>
      }
    >
      {nothing ? (
        <Empty title="No pings">Nothing ran here on this day.</Empty>
      ) : (
        <div className={styles.replay}>
          <Stage
            chunk={chunk}
            lines={lines}
            city={isWholeCity(scope)}
            color={color}
            id={id}
            run={run}
            stop={stop}
            camera={cam}
            onCamera={(next) => set({ cam: next }, { replace: true })}
            fit={fit}
            following={follow}
            onRun={openRun}
            onFollow={(on) => set({ follow: on }, { replace: true })}
          >
            <MapLegend color={color} />
          </Stage>
          <div className={styles.deck}>
            <Transport chunk={chunk} counts={counts.data} domain={domain} speed={speed} onSpeed={(next) => set({ speed: next }, { replace: true })} />
            <Timeline counts={counts.data} domain={domain} run={run && [run.from, run.to]} />
          </div>
        </div>
      )}
    </View>
  )
}
