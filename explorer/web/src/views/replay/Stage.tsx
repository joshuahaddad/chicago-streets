import type { PickingInfo } from '@deck.gl/core'
import { type ReactNode, useEffect, useMemo, useRef } from 'react'
import { formatDelay, formatDistance, formatDuration, formatSpeed } from '@/lib/format'
import { select } from '@/lib/selection'
import { formatServiceTime } from '@/lib/time'
import { verdictOf } from '@/lib/tokens'
import type { RunId } from '@/lib/types'
import { type Bounds, type Camera, MapView } from '@/map/MapView'
import { TooltipRows } from '@/ui/Tooltip'
import { BusCard } from './BusCard.tsx'
import { useClock } from './clock.ts'
import type { Chunk, LineSet } from './data.ts'
import { type Bus, type ColorBy, busAt, busOf, colorsOf, draw, frameFor } from './frame.ts'
import { frameLayers, lineLayers, recentPings, ringLayer, runLayers, runLineLayer } from './layers.ts'
import { OFF_LINE_FT } from './motion.ts'
import type { Run } from './useReplay.ts'
import styles from './replay.module.css'

/** Under this many vehicles in sight of the filter, buses are drawn bigger. */
const FEW = 220
const FOLLOW_ZOOM = 14.5
const SETTLE_MS = 700

type Props = {
  chunk: Chunk | undefined
  lines: LineSet | undefined
  city: boolean
  color: ColorBy
  id: RunId | undefined
  run: Run | undefined
  stop: string | undefined
  camera: Camera | undefined
  onCamera: (camera: Camera) => void
  fit: Bounds | undefined
  following: boolean
  onFollow: (on: boolean) => void
  /** Opens the run of a bus clicked at `s`. */
  onRun: (bus: Bus, s: number) => void
  children: ReactNode
}

const busRows = (bus: Bus) => [
  { label: 'at its last stop', value: formatDelay(bus.delay) },
  { label: 'speed', value: formatSpeed(bus.speed) },
  { label: bus.quiet ? 'silent for' : 'since its last ping', value: formatDuration(Math.floor(bus.age)) },
  ...(bus.verdict === 'kept' ? [] : [{ label: 'verdict', value: verdictOf(bus.verdict).label }]),
  ...(bus.placeError > OFF_LINE_FT ? [{ label: 'from its line', value: formatDistance(bus.placeError) }] : []),
]

/** Keeps the map on a bus. A drag gives the map back, and a zoom is waited for. */
function useFollow(following: boolean, onFollow: (on: boolean) => void) {
  const held = useRef(0)
  const down = useRef<{ x: number; y: number }>(undefined)
  const hold = () => {
    held.current = performance.now() + SETTLE_MS
  }
  return {
    isHeld: () => performance.now() < held.current,
    handlers: following
      ? {
          onWheelCapture: hold,
          onPointerDownCapture: (event: React.PointerEvent) => {
            down.current = { x: event.clientX, y: event.clientY }
            hold()
          },
          onPointerMoveCapture: (event: React.PointerEvent) => {
            const from = down.current
            if (from && event.isPrimary && Math.hypot(event.clientX - from.x, event.clientY - from.y) > 8) {
              down.current = undefined
              onFollow(false)
            }
          },
          onPointerUpCapture: () => {
            down.current = undefined
          },
        }
      : {},
  }
}

export function Stage(props: Props) {
  const { chunk, lines, city, color, id, run, stop, camera, onCamera, fit, following, onFollow, onRun, children } = props
  const { s } = useClock()

  const still = useMemo(
    () => (lines ? lineLayers(lines, { faint: city, selectedStop: stop, onStop: (d) => select({ type: 'stop', stpid: d.stpid }) }) : []),
    [lines, city, stop],
  )
  const runLine = useMemo(() => (run ? [runLineLayer(run.chunk, run.lines)] : []), [run])

  const drawing = useMemo(
    () => (chunk && lines ? { chunk, lines, frame: frameFor(chunk), colors: colorsOf(chunk, color) } : undefined),
    [chunk, lines, color],
  )
  const moving = useMemo(() => {
    if (!drawing) return undefined
    draw(drawing.frame, drawing.chunk, drawing.lines, drawing.colors, s)
    return frameLayers(drawing.frame, {
      few: drawing.chunk.buses < FEW,
      verdicts: color === 'verdict',
      onBus: (index) => {
        const bus = busAt(drawing.chunk, drawing.lines, index, s)
        if (bus) onRun(bus, s)
      },
    })
  }, [drawing, s, color, onRun])
  // While the next pings load, the last picture stays.
  const shown = useRef(moving)
  useEffect(() => {
    if (moving) shown.current = moving
  })

  const [newest, count] = run ? recentPings(run.chunk, s) : [-1, 0]
  const recent = useMemo(() => (run ? runLayers(run.chunk, run.lines, newest, count) : []), [run, newest, count])

  const bus = run && busAt(run.chunk, run.lines, 0, s)
  const now = id && !bus && drawing ? busAt(drawing.chunk, drawing.lines, busOf(drawing.chunk, id.vid), s) : undefined
  const other = now && now.stst !== id?.stst ? now : undefined
  // oxlint-disable-next-line react/refs -- the last picture, only read when there is no new one
  const layers = [...still, ...runLine, ...recent, ...(moving ?? shown.current ?? []), ...(bus ? [ringLayer('chosen-bus', [bus])] : [])]

  const follow = useFollow(following, onFollow)
  const zoom = Math.max(camera?.[2] ?? FOLLOW_ZOOM, 11)
  const followed: Camera | undefined = following && bus && !follow.isHeld() ? [bus.lon, bus.lat, zoom] : camera

  const tooltip = ({ layer, index, object }: PickingInfo) => {
    if (layer?.id === 'buses' && drawing) {
      const over = busAt(drawing.chunk, drawing.lines, index, s)
      return over && <TooltipRows title={`Bus ${over.vid}, route ${over.rt}`} rows={busRows(over)} />
    }
    if (layer?.id === 'stops') return `${object.stpnm} (${object.stpid})`
    if (layer?.id === 'run-pings' && run) {
      const { track, verdict, speed } = run.chunk
      const i = object as number
      return (
        <TooltipRows
          title={`Ping at ${formatServiceTime(track.s[i]!, { withSeconds: true })}`}
          rows={[
            { label: 'verdict', value: verdictOf(verdict.values[verdict.code[i]!]).label },
            { label: 'along its pattern', value: formatDistance(track.pdist[i]) },
            { label: 'from its line', value: formatDistance(track.placeError[i]) },
            { label: 'speed to here', value: formatSpeed(speed[i]) },
          ]}
        />
      )
    }
    return null
  }

  return (
    <div className={styles.stage} {...follow.handlers}>
      <MapView layers={layers} camera={followed} onCamera={onCamera} fit={fit} tooltip={tooltip}>
        {children}
      </MapView>
      {id && run && (
        <BusCard
          id={id}
          run={run}
          bus={bus}
          other={other}
          following={following}
          onFollow={onFollow}
          onOther={(d) => onRun(d, s)}
        />
      )}
      {!chunk && (
        <div className={styles.loading} role="status">
          Loading pings…
        </div>
      )}
    </div>
  )
}
