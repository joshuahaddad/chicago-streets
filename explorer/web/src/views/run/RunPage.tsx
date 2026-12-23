import { ChevronLeft, ChevronRight, List, X } from 'lucide-react'
import { type ReactNode, useCallback, useMemo, useState } from 'react'
import { FlagButton } from '@/app/FlagButton'
import type { PlotView } from '@/chart/Plot'
import { formatDelay, formatDistance, formatDuration, formatNumber } from '@/lib/format'
import { formatRunId, viewHref } from '@/lib/links'
import { select, useSelection } from '@/lib/selection'
import { formatClock, formatDay, formatServiceTime } from '@/lib/time'
import { VERDICTS, type Verdict, bracketSteps, ink, verdictStyle } from '@/lib/tokens'
import type { RunId } from '@/lib/types'
import { useApi } from '@/lib/useApi'
import { useUrlState } from '@/lib/useUrlState'
import { Async } from '@/ui/Async'
import { Legend, Mark, VerdictLegend } from '@/ui/Legend'
import { Link } from '@/ui/Link'
import { View } from '@/ui/View'
import { Segmented } from '@/ui/controls'
import { DroppedList } from './DroppedList'
import { ForecastBar } from './Forecasts'
import { type Forecast, placeForecasts } from './forecast'
import { type Pointed, RunChart } from './RunChart'
import { RunMap } from './RunMap'
import { StopTable } from './StopTable'
import { FAR_OFF_FT, LONG_S, type Model, type NearRun, type Ping, type RunAnswer, type Stop, isLabelled, modelOf, pingNear, stopKey } from './model'
import { FIRST_CTA_DAY, runApi, runHref, runParams } from './params'
import styles from './run.module.css'

function Step({ href, label, children }: { href: string | undefined; label: string; children: ReactNode }) {
  return href ? (
    <Link href={href} className={styles.step} aria-label={label} title={label}>
      {children}
    </Link>
  ) : (
    <span className={styles.step} aria-hidden data-off>
      {children}
    </span>
  )
}

const busLabel = (r: NearRun | undefined) => (r ? `Route ${r.rt} at ${formatServiceTime(r.stst)}` : '')

/** Steps to the bus's run before and after, and to the same trip on the exported day before and after. */
function Neighbours({ run }: { run: RunId }) {
  const near = useApi(runApi.near(run))
  const withPanel = useSelection()?.type === 'run'
  const [{ cta }] = useUrlState(runParams)
  if (!near.data || near.stale) return null
  const { bus, trip } = near.data
  const inDay = bus.findIndex((r) => r.stst === run.stst)
  const others = trip.filter((r) => r.day !== run.day)
  const days = new Set(others.map((r) => r.day)).size
  const before = others.findLast((r) => r.day < run.day)
  const after = others.find((r) => r.day > run.day)
  const href = (r: NearRun | undefined, day = run.day) => r && runHref({ day, vid: r.vid, stst: r.stst }, r.rt, { withPanel, cta })
  return (
    <>
      <span className={styles.steps}>
        <Step href={href(bus[inDay - 1])} label={`This bus’s run before: ${busLabel(bus[inDay - 1])}`}>
          <ChevronLeft size={15} aria-hidden />
        </Step>
        Bus’s run {inDay + 1} of {bus.length}
        <Step href={href(bus[inDay + 1])} label={`This bus’s next run: ${busLabel(bus[inDay + 1])}`}>
          <ChevronRight size={15} aria-hidden />
        </Step>
      </span>
      <span className={styles.steps}>
        <Step href={before && href(before, before.day)} label={before ? `Same trip, ${formatDay(before.day)}, bus ${before.vid}` : ''}>
          <ChevronLeft size={15} aria-hidden />
        </Step>
        {days > 0 ? `Same trip, ${days} other ${days === 1 ? 'day' : 'days'}` : 'Trip on no other day'}
        <Step href={after && href(after, after.day)} label={after ? `Same trip, ${formatDay(after.day)}, bus ${after.vid}` : ''}>
          <ChevronRight size={15} aria-hidden />
        </Step>
      </span>
    </>
  )
}

const maxBy = <T,>(items: T[], value: (item: T) => number | null) =>
  items.reduce<T | undefined>((best, item) => ((value(item) ?? -1) > (best === undefined ? -1 : (value(best) ?? -1)) ? item : best), undefined)

function Fact({ label, value, odd = false, onClick }: { label: string; value: string; odd?: boolean; onClick?: (() => void) | undefined }) {
  const body = (
    <>
      {label} <strong>{value}</strong>
    </>
  )
  return onClick ? (
    <button type="button" className={styles.fact} data-odd={odd || undefined} onClick={onClick}>
      {body}
    </button>
  ) : (
    <span className={styles.fact}>{body}</span>
  )
}

type Pin = { ping?: Ping | undefined; stop?: Stop | undefined }

/** What a reader would check first. Each one that names a place on the chart goes there. */
function Facts({ model, onGo, onDropped }: { model: Model; onGo: (pin: Pin, from: number, to: number) => void; onDropped: () => void }) {
  const { run, stops, pings, sec, silences } = model
  const widest = maxBy(stops.filter(isLabelled), (s) => s.bracket_s)
  const silence = maxBy(silences, (s) => s.to - s.from)
  const farthest = maxBy(pings.filter((p) => p.verdict === 'kept'), (p) => p.place_error_ft)
  const dropped = pings.filter((p) => p.verdict !== 'kept' && p.verdict !== 'before_start').length
  return (
    <div className={styles.facts}>
      <Fact label="Labelled" value={run.stops_expected === null ? 'none, no stored pattern' : `${run.stops_labelled} of ${run.stops_expected} stops`} />
      {run.withdrawn > 0 && <Fact label="Withdrawn" value={formatNumber(run.withdrawn)} />}
      {run.median_delay_s !== null && <Fact label="Median delay" value={formatDelay(run.median_delay_s)} />}
      {widest?.from_ping && widest.to_ping && (
        <Fact
          label="Bracket up to"
          value={formatDuration(widest.bracket_s)}
          odd={widest.bracket_s! > LONG_S}
          onClick={() => onGo({ stop: widest }, sec(widest.from_ping!), sec(widest.to_ping!))}
        />
      )}
      {silence && (
        <Fact label="Silent for" value={formatDuration(silence.to - silence.from)} odd onClick={() => onGo({}, silence.from, silence.to)} />
      )}
      {farthest?.place_error_ft && farthest.place_error_ft >= FAR_OFF_FT && (
        <Fact
          label="Off its line by"
          value={formatDistance(farthest.place_error_ft)}
          odd
          onClick={() => onGo({ ping: farthest }, sec(farthest.tmstmp), sec(farthest.tmstmp))}
        />
      )}
      {dropped > 0 && <Fact label="Pings set aside" value={`${dropped} of ${run.pings}`} odd onClick={onDropped} />}
    </div>
  )
}

const at = (epochMs: number) => formatClock(epochMs, { withSeconds: true })

/** What is pinned, in words, with its flag. */
function Pinned({ run, ping, stop, onClear }: { run: RunId; ping: Ping | undefined; stop: Stop | undefined; onClear: () => void }) {
  if (!ping && !stop) return <p className={styles.pinned}>Point at a ping or a stop to read it. Click to pin it here and flag it.</p>
  return (
    <div className={styles.pinned} data-on>
      {ping ? (
        <p>
          <Mark {...verdictStyle[ping.verdict]} /> <strong className="num">{at(ping.tmstmp)}</strong> <strong>{verdictStyle[ping.verdict].label}.</strong>{' '}
          {ping.why}
        </p>
      ) : (
        <p>
          <strong>{stop!.stpnm}</strong>{' '}
          {stop!.departed_at === null
            ? 'No label: the run has no kept ping on both sides of it.'
            : stop!.withdrawn
              ? `Its departure at ${at(stop!.departed_at)}, from a bracket of ${formatDuration(stop!.bracket_s)}, was withdrawn at ${at(stop!.known_at!)}.`
              : `Departed ${at(stop!.departed_at)}, somewhere in the ${formatDuration(stop!.bracket_s)} between two pings${
                  stop!.scheduled_at === null ? '. Not in the schedule' : `. Scheduled ${at(stop!.scheduled_at)}, so ${formatDelay(stop!.delay_s)}`
                }.`}
        </p>
      )}
      {stop && (
        <button type="button" className="btn btn-quiet" onClick={() => select({ type: 'stop', stpid: stop.stpid })}>
          Stop details
        </button>
      )}
      <FlagButton
        key={ping?.tmstmp ?? stopKey(stop!)}
        target={ping ? { type: 'ping', id: `${formatRunId(run)}/${ping.tmstmp}` } : { type: 'run', id: formatRunId(run) }}
      />
      <button type="button" className="icon-btn" aria-label="Unpin" onClick={onClear}>
        <X size={15} aria-hidden />
      </button>
    </div>
  )
}

const Key = ({ label, d, color, dash }: { label: string; d: string; color: string; dash?: string }) => (
  <li>
    <svg width={16} height={16} viewBox="0 0 16 16" aria-hidden>
      <path d={d} fill="none" stroke={color} strokeWidth={1.75} strokeDasharray={dash} />
    </svg>
    {label}
  </li>
)

const countVerdicts = (pings: Ping[]) =>
  Object.fromEntries(VERDICTS.map((v) => [v, pings.filter((p) => p.verdict === v).length])) as Record<Verdict, number>

function RunBody({ run, answer }: { run: RunId; answer: RunAnswer }) {
  const model = useMemo(() => modelOf(answer), [answer])
  const [{ ping: pingAt, stop: stopAt, list, x, y, cam, cta, ask }, set] = useUrlState(runParams)
  const [pointed, setPointed] = useState<Pointed & { from: 'chart' | 'map' | 'list' }>()

  const ping = useMemo(() => model.pings.find((p) => p.tmstmp === pingAt), [model, pingAt])
  const stop = useMemo(() => model.stops.find((s) => stopKey(s) === stopAt), [model, stopAt])
  const view = useMemo<PlotView | undefined>(() => (x && y ? { x, y } : undefined), [x, y])
  const setView = useCallback((next: PlotView | undefined) => set({ x: next?.x, y: next?.y }, { replace: true }), [set])
  const pin = useCallback(
    (next: Pin) => set({ ping: next.ping?.tmstmp, stop: next.stop && stopKey(next.stop), ...(next.stop ? { list: 'stops' as const } : {}) }),
    [set],
  )
  const pointFrom = useCallback(
    (from: 'chart' | 'map' | 'list') => (next: Pointed | undefined) => setPointed(next && { ...next, from }),
    [],
  )
  const onChart = useMemo(() => pointFrom('chart'), [pointFrom])
  const onMap = useMemo(() => pointFrom('map'), [pointFrom])
  const onPing = useCallback((p: Ping | undefined) => pointFrom('list')(p && { t: model.sec(p.tmstmp), ping: p }), [model, pointFrom])
  const onStop = useCallback(
    (s: Stop | undefined) => pointFrom('list')(s && { t: s.departed_at === null ? Number.NaN : model.sec(s.departed_at), stop: s }),
    [model, pointFrom],
  )
  const pinStop = useCallback((s: Stop | undefined) => pin({ stop: s }), [pin])
  const pinPing = useCallback((p: Ping) => pin({ ping: p }), [pin])

  const goTo = (next: Pin, from: number, to: number) => {
    const pad = Math.max(300, (to - from) * 0.35)
    const inside = model.pings.filter((p) => model.sec(p.tmstmp) >= from - pad && model.sec(p.tmstmp) <= to + pad).map((p) => p.along)
    const [low, high] = [Math.min(...inside), Math.max(...inside)]
    const room = Math.max(1500, (high - low) * 0.12)
    set({
      ping: next.ping?.tmstmp,
      stop: next.stop && stopKey(next.stop),
      x: [Math.max(model.x[0], from - pad), Math.min(model.x[1], to + pad)],
      y: [Math.max(model.y[0], low - room), Math.min(model.y[1], high + room)],
    })
  }

  const answered = useApi(cta ? runApi.cta(run) : null)
  const forecasts = useMemo(() => (answered.data ? placeForecasts(model, answered.data) : undefined), [model, answered.data])
  const halfway = (model.run.first_ping + model.run.last_ping) / 2
  const chosen = forecasts && (forecasts.find((f) => f.made_at === ask) ?? forecasts.findLast((f) => f.made_at <= halfway) ?? forecasts[0])
  const choose = useCallback((f: Forecast) => set({ ask: f.made_at }, { replace: true }), [set])

  const t = pointed && Number.isFinite(pointed.t) ? pointed.t : undefined
  const elsewhere = pointed && pointed.from !== 'chart' ? pointed : undefined
  const counts = useMemo(() => countVerdicts(model.pings), [model])
  const setAside = model.pings.length - counts.kept
  const pings = useMemo(() => [ping, elsewhere?.ping], [ping, elsewhere?.ping])
  const stops = useMemo(() => [stop, elsewhere?.stop], [stop, elsewhere?.stop])
  const nearestPing = pointed && !pointed.stop ? (pointed.ping ?? pingNear(model, pointed.t)) : undefined
  const mapPings = useMemo(() => [ping, nearestPing], [ping, nearestPing])
  const mapStops = useMemo(() => [stop, pointed?.stop], [stop, pointed?.stop])

  return (
    <div className={styles.page}>
      <Facts model={model} onGo={goTo} onDropped={() => set({ list: 'dropped' })} />
      <div className={styles.columns}>
        <div className={styles.main}>
          <Pinned run={run} ping={ping} stop={ping ? undefined : stop} onClear={() => pin({})} />
          {answered.error && (
            <p className={styles.forecasts} role="alert">
              {answered.error.message}
            </p>
          )}
          {forecasts && <ForecastBar forecasts={forecasts} chosen={chosen} onChoose={choose} />}
          <div className={styles.legends}>
            <VerdictLegend counts={counts} />
            {!forecasts && (
              <>
                <ul>
                  <Key label="Schedule" d="M1 13 L15 3" dash="2 3" color={ink.muted} />
                  <Key label="Departure" d="M8 3 V13" color={ink.text} />
                  {model.run.withdrawn > 0 && <Key label="Withdrawn" d="M5.5 3 h5 v10 h-5 Z" color={ink.muted} />}
                </ul>
                <Legend title="Bracket" items={bracketSteps.map((s) => ({ ...s, shape: 'line' }))} />
              </>
            )}
          </div>
          <RunChart
            model={model}
            view={view}
            onView={setView}
            pings={pings}
            stops={stops}
            cursor={t}
            onPoint={onChart}
            onPin={pin}
            forecasts={forecasts}
            chosen={chosen}
            onChoose={choose}
          />
        </div>
        <div className={styles.side}>
          <RunMap
            model={model}
            camera={cam}
            onCamera={(next) => set({ cam: next }, { replace: true })}
            pings={mapPings}
            stops={mapStops}
            t={t}
            onPoint={onMap}
            onPin={pin}
          />
          <div className={styles.lists}>
            <div className={styles.listHead}>
              <Segmented
                label="List"
                value={list}
                options={[
                  { value: 'stops', label: `Stops ${model.stops.length}` },
                  { value: 'dropped', label: `Pings not kept ${setAside}` },
                ]}
                onChange={(next) => set({ list: next })}
              />
            </div>
            {list === 'stops' ? (
              <StopTable stops={model.stops} pinned={stop} onPin={pinStop} onPoint={onStop} />
            ) : (
              <DroppedList pings={model.pings} pinned={ping} onPin={pinPing} onPoint={onPing} />
            )}
          </div>
        </div>
      </div>
    </div>
  )
}

/** Loads and shows CTA's forecasts for the run, which are read from the database only when asked for. */
function CtaButton({ run }: { run: RunId }) {
  const [{ cta }, set] = useUrlState(runParams)
  const { status } = useApi(cta ? runApi.cta(run) : null)
  const none = run.day < FIRST_CTA_DAY
  return (
    <button
      type="button"
      className="btn"
      aria-pressed={cta}
      disabled={none && !cta}
      title={none ? `CTA’s predictions are stored from ${FIRST_CTA_DAY}` : undefined}
      onClick={() => set({ cta: !cta, ask: undefined, x: undefined, y: undefined })}
    >
      {cta ? (status === 'loading' ? 'Loading CTA preds…' : 'Hide CTA preds') : 'Show CTA preds'}
    </button>
  )
}

export function RunPage({ run }: { run: RunId }) {
  const answer = useApi(runApi.run(run), { keep: false })
  const row = answer.data?.run
  const rtdir = answer.data?.stretches.findLast((s) => s.rtdir)?.rtdir
  return (
    <View
      toolbar={
        <>
          <Link className={`btn ${styles.back}`} href={viewHref('run', { day: run.day, ...(row ? { rt: row.rt } : {}) })}>
            <List size={14} aria-hidden /> Runs
          </Link>
          <h2 className={styles.title}>
            Bus {run.vid}, {formatServiceTime(run.stst)} trip
            {row && (
              <span className="muted">
                {' '}
                Route {row.rts.join(' and ')}
                {rtdir && ` ${rtdir.toLowerCase()}`}
                {row.des && ` to ${row.des}`}
              </span>
            )}
          </h2>
          <Neighbours run={run} />
          <CtaButton run={run} />
          <FlagButton target={{ type: 'run', id: formatRunId(run) }} label="Flag run" />
        </>
      }
    >
      <Async result={answer} label="the run">
        {(data) => <RunBody key={formatRunId(run)} run={run} answer={data} />}
      </Async>
    </View>
  )
}
