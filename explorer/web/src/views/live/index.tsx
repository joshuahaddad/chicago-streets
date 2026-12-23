import { CircleAlert, Radio } from 'lucide-react'
import { useEffect, useMemo, useState } from 'react'
import { api } from '@/lib/api'
import { formatDuration, formatNumber } from '@/lib/format'
import { defineParams, p } from '@/lib/params'
import { fetchQuery } from '@/lib/query'
import { useScope } from '@/lib/selection'
import { formatClock } from '@/lib/time'
import { bracketSteps } from '@/lib/tokens'
import type { Pattern } from '@/lib/types'
import { useUrlState } from '@/lib/useUrlState'
import { MapView, boundsOf } from '@/map/MapView'
import { patternLayers } from '@/map/layers'
import { ErrorState, Loading } from '@/ui/Async'
import { Legend } from '@/ui/Legend'
import { TooltipRows } from '@/ui/Tooltip'
import { View } from '@/ui/View'
import { ringLayer } from '../replay/layers.ts'
import { LiveCard } from './LiveCard.tsx'
import { type Feed, type LiveBus, STOPPED_AFTER_S, secondsSince, useFeed } from './feed.ts'
import { liveLayers } from './layers.ts'
import styles from './live.module.css'

const params = defineParams({ bus: p.str(), cam: p.camera() })
const CITY = [-87.83, 41.66, -87.53, 42.07] as const
const MOST_PATTERNS = 16

/** The stored patterns of some pids. One that isn't in the exported files is left out. */
function usePatterns(pids: string): Pattern[] {
  const [patterns, setPatterns] = useState<Pattern[]>([])
  useEffect(() => {
    const abort = new AbortController()
    const wanted = pids ? pids.split(',').map(Number) : []
    void Promise.all(wanted.map((pid) => fetchQuery(api.pattern(pid), abort.signal).catch(() => undefined))).then((found) => {
      if (!abort.signal.aborted) setPatterns(found.filter((d) => d !== undefined))
    })
    return () => abort.abort()
  }, [pids])
  return patterns
}

const median = (values: number[]) => values.toSorted((a, b) => a - b)[values.length >> 1]

/** Whether this is now, said first and plainly. */
function Status({ feed }: { feed: Feed }) {
  const { picture, now, readAt, error } = feed
  const newest = picture?.newest_ping
  const age = newest ? secondsSince(now, newest) : undefined
  const stopped = age !== undefined && age > STOPPED_AFTER_S
  if (error || stopped || age === undefined) {
    return (
      <div className={styles.stopped} role="alert">
        <CircleAlert size={16} aria-hidden />
        <strong>{(error ?? (stopped ? 'The feed has stopped' : 'No positions are stored')).replace(/[^.?]$/, '$&.')}</strong>
        {newest && age !== undefined && (
          <span>
            The map is old: its newest ping is from {formatClock(newest, { withSeconds: true })}, {formatDuration(Math.floor(age))} ago.
          </span>
        )}
        {error && readAt && <span>Last read at {formatClock(readAt, { withSeconds: true })}.</span>}
      </div>
    )
  }
  const lag = median(picture!.buses.map((bus) => secondsSince(bus.inserted_at, bus.tmstmp)))
  return (
    <div className={styles.running} role="status">
      <Radio size={16} aria-hidden />
      <strong>Running.</strong>
      <span className="num">Newest ping {Math.floor(age)} s ago</span>
      <span className="muted num">A ping reaches us {formatDuration(lag)} after the bus sends it (median)</span>
    </div>
  )
}

function AgeLegend({ buses, now }: { buses: LiveBus[]; now: number }) {
  const counts = bracketSteps.map(() => 0)
  for (const bus of buses) counts[bracketSteps.findIndex((step) => secondsSince(now, bus.tmstmp) <= step.upTo)]!++
  return (
    <Legend
      title={`${formatNumber(buses.length)} buses by newest ping`}
      items={bracketSteps.map((step, i) => ({ ...step, label: `${step.label} ago`, shape: i < 2 ? 'circle' : 'ring', count: counts[i]! }))}
    />
  )
}

export default function Live() {
  const { rt, pid } = useScope()
  const [{ bus: vid, cam }, set] = useUrlState(params)
  const feed = useFeed()
  const all = feed?.picture?.buses
  const buses = useMemo(() => (all ?? []).filter((d) => (!rt || d.rt === rt) && (!pid || d.pid === pid)), [all, rt, pid])
  const chosen = all?.find((d) => d.vid === vid)

  const pids = useMemo(() => {
    const wanted = pid ? [pid] : rt ? [...new Set(buses.map((d) => d.pid))].toSorted((a, b) => a - b) : []
    if (chosen && !wanted.includes(chosen.pid)) wanted.unshift(chosen.pid)
    return wanted.slice(0, MOST_PATTERNS).join(',')
  }, [buses, rt, pid, chosen])
  const patterns = usePatterns(pids)

  // Ages are drawn in steps of 5 s, so the layers aren't rebuilt every second.
  const now = feed ? Math.floor(feed.now / 5000) * 5000 : 0
  const layers = useMemo(
    () => [
      ...patterns.flatMap((pattern) => patternLayers({ pattern, width: 3, stops: patterns.length === 1 || pattern.pid === chosen?.pid })),
      ...liveLayers(buses, now, (d) => set({ bus: d.vid })),
      ringLayer('chosen-bus', chosen ? [chosen] : []),
    ],
    [patterns, buses, now, chosen, set],
  )
  const scoped = rt !== undefined || pid !== undefined
  const fit = useMemo(() => (scoped ? boundsOf(patterns.flatMap((d) => d.points)) : undefined) ?? CITY, [scoped, patterns])

  if (!feed) return <Loading label="Asking for the newest positions" />
  if (!feed.picture) return <ErrorState error={new Error(feed.error ?? 'No positions are stored')} />

  const { newest_ping: newest } = feed.picture
  const old = feed.error !== undefined || newest === null || secondsSince(feed.now, newest) > STOPPED_AFTER_S
  return (
    <View toolbar={<Status feed={feed} />}>
      <div className={styles.live} data-old={old || undefined}>
        <MapView
          layers={layers}
          fit={fit}
          camera={cam}
          onCamera={(next) => set({ cam: next }, { replace: true })}
          tooltip={({ layer, object }) => {
            if (layer?.id.endsWith('-stops')) return object.stpnm
            if (layer?.id !== 'heard' && layer?.id !== 'quiet') return null
            const bus = object as LiveBus
            return (
              <TooltipRows
                title={`Bus ${bus.vid}, route ${bus.rt}`}
                rows={[{ label: 'since its newest ping', value: formatDuration(Math.floor(secondsSince(feed.now, bus.tmstmp))) }]}
              />
            )
          }}
        >
          <AgeLegend buses={buses} now={feed.now} />
        </MapView>
        {chosen && <LiveCard bus={chosen} now={feed.now} pattern={patterns.find((d) => d.pid === chosen.pid)} onClose={() => set({ bus: undefined })} />}
        {vid && !chosen && <div className={styles.gone}>Bus {vid} hasn’t been heard from in the last 15 minutes of the feed.</div>}
      </div>
    </View>
  )
}
