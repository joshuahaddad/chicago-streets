import { Minus, Plus, RotateCcw } from 'lucide-react'
import {
  type KeyboardEvent,
  type PointerEvent,
  type ReactNode,
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from 'react'
import { useSize } from '@/lib/dom'
import { type Domain, type Scale, clamp, linear, numberTicks } from '@/lib/scale'
import { formatServiceTime, timeTicks } from '@/lib/time'
import { type Shape, ink } from '@/lib/tokens'
import { Tooltip } from '@/ui/Tooltip'
import { isOutline, shapePath } from './shapes'

type Each<T> = T | ((index: number) => T)
type Values = ArrayLike<number>

/** Things a plot draws, in order. NaN in `x` or `y` breaks a line and hides a point. */
export type PlotMark =
  | {
      type: 'line'
      id: string
      x: Values
      y: Values
      /** One colour, or the colour of the segment that ends at a point. */
      color: Each<string>
      width?: number
      dim?: boolean
      hit?: boolean
    }
  | {
      type: 'points'
      id: string
      x: Values
      y: Values
      color: Each<string>
      shape?: Each<Shape>
      size?: number
      dim?: boolean
      hit?: boolean
    }
  | { type: 'rule'; id: string; axis: 'x' | 'y'; at: number; label?: string }
  | { type: 'band'; id: string; axis: 'x' | 'y'; from: number; to: number; color: string; label?: string }
  | { type: 'draw'; id: string; draw: (ctx: CanvasRenderingContext2D, scales: { x: Scale; y: Scale }) => void }

/** The point nearest the pointer: which mark, and its index in that mark's arrays. */
export type PlotHit = { id: string; index: number; x: number; y: number }

export type PlotAxis = {
  /** The whole extent, which is what Reset goes back to. */
  domain: Domain
  /** `service-time` reads values as seconds of the service day, `distance` as feet, with ticks in miles. */
  kind?: 'number' | 'service-time' | 'distance'
  label?: string
  format?: (value: number) => string
  /** Fixed ticks, such as the stops of a pattern. Ones that would overlap are skipped. */
  ticks?: { value: number; label: string }[]
}

export type PlotView = { x: Domain; y: Domain }

type Props = {
  label: string
  x: PlotAxis
  y: PlotAxis
  /** Memoise these: a new array redraws the canvas and rebuilds the hover index. The axes don't need it. */
  marks: PlotMark[]
  /** A height in px. Without one the plot fills its parent. */
  height?: number
  /** Which axes zoom and pan. */
  zoom?: 'x' | 'xy' | 'none'
  /** The part shown, to keep it in the URL. Leave both out and the plot keeps it itself. */
  view?: PlotView | undefined
  onView?: (view: PlotView | undefined) => void
  /** A vertical line that moves without a redraw, for a playhead. */
  cursor?: number | undefined
  /** A fixed width for the y labels, cut to fit it, so that charts stacked on one time axis line up. */
  gutter?: number
  tooltip?: (hit: PlotHit) => ReactNode
  /** Where the pointer is in data units, with the nearest point if one is close. Both null once it leaves. */
  onHover?: (hit: PlotHit | null, at: { x: number; y: number } | null) => void
  /** A click, with the nearest point if one is close and the place clicked in data units. */
  onClick?: (hit: PlotHit | null, at: { x: number; y: number }) => void
}

const FONT = '11px system-ui, -apple-system, "Segoe UI", sans-serif'
const REACH = 24
const TOP = 10
const BOTTOM = 26
const RIGHT = 14
const MILE = 5280

type Index = { xs: Float64Array; ys: Float64Array; mark: Uint32Array; point: Uint32Array }

function buildIndex(marks: PlotMark[]): Index {
  const hittable = marks.flatMap((m, i) => ((m.type === 'line' || m.type === 'points') && m.hit !== false ? [{ m, i }] : []))
  const total = hittable.reduce((sum, { m }) => sum + m.x.length, 0)
  const xs = new Float64Array(total)
  const ys = new Float64Array(total)
  const mark = new Uint32Array(total)
  const point = new Uint32Array(total)
  let n = 0
  for (const { m, i } of hittable) {
    for (let k = 0; k < m.x.length; k++) {
      const x = m.x[k]!
      const y = m.y[k]!
      if (Number.isNaN(x) || Number.isNaN(y)) continue
      xs[n] = x
      ys[n] = y
      mark[n] = i
      point[n] = k
      n += 1
    }
  }
  const order = new Uint32Array(n).map((_, i) => i).toSorted((a, b) => xs[a]! - xs[b]!)
  const by = <A extends Float64Array | Uint32Array>(from: A, to: A) => {
    for (let i = 0; i < n; i++) to[i] = from[order[i]!]!
    return to
  }
  return {
    xs: by(xs, new Float64Array(n)),
    ys: by(ys, new Float64Array(n)),
    mark: by(mark, new Uint32Array(n)),
    point: by(point, new Uint32Array(n)),
  }
}

function firstAtLeast(values: Float64Array, wanted: number): number {
  let low = 0
  let high = values.length
  while (low < high) {
    const mid = (low + high) >> 1
    if (values[mid]! < wanted) low = mid + 1
    else high = mid
  }
  return low
}

function nearest(index: Index, marks: PlotMark[], x: Scale, y: Scale, px: number, py: number): PlotHit | null {
  const stop = x.invert(px + REACH)
  let best = -1
  let bestDistance = REACH * REACH
  for (let i = firstAtLeast(index.xs, x.invert(px - REACH)); i < index.xs.length && index.xs[i]! <= stop; i++) {
    const distance = (x(index.xs[i]!) - px) ** 2 + (y(index.ys[i]!) - py) ** 2
    if (distance <= bestDistance) {
      best = i
      bestDistance = distance
    }
  }
  if (best < 0) return null
  return { id: marks[index.mark[best]!]!.id, index: index.point[best]!, x: index.xs[best]!, y: index.ys[best]! }
}

const of = <T,>(each: Each<T>, index: number): T => (typeof each === 'function' ? (each as (i: number) => T)(index) : each)

function drawLine(ctx: CanvasRenderingContext2D, mark: PlotMark & { type: 'line' }, x: Scale, y: Scale, view: PlotView) {
  const paths = new Map<string, Path2D>()
  let lastColor: string | undefined
  let drawn = -1
  for (let i = 1; i < mark.x.length; i++) {
    const x0 = mark.x[i - 1]!
    const x1 = mark.x[i]!
    const y0 = mark.y[i - 1]!
    const y1 = mark.y[i]!
    if (Number.isNaN(x0 + x1 + y0 + y1)) continue
    if ((x0 < view.x[0] && x1 < view.x[0]) || (x0 > view.x[1] && x1 > view.x[1])) continue
    const color = of(mark.color, i)
    let path = paths.get(color)
    if (!path) paths.set(color, (path = new Path2D()))
    if (drawn !== i - 1 || color !== lastColor) path.moveTo(x(x0), y(y0))
    path.lineTo(x(x1), y(y1))
    drawn = i
    lastColor = color
  }
  ctx.lineWidth = mark.width ?? 2
  ctx.lineJoin = 'round'
  ctx.lineCap = 'round'
  for (const [color, path] of paths) {
    ctx.strokeStyle = color
    ctx.stroke(path)
  }
}

function drawPoints(ctx: CanvasRenderingContext2D, mark: PlotMark & { type: 'points' }, x: Scale, y: Scale, view: PlotView) {
  const radius = (mark.size ?? 8) / 2
  const filled = new Map<string, Path2D>()
  const outlined = new Map<string, Path2D>()
  let count = 0
  for (let i = 0; i < mark.x.length; i++) {
    const vx = mark.x[i]!
    const vy = mark.y[i]!
    if (!(vx >= view.x[0] && vx <= view.x[1] && vy >= view.y[0] && vy <= view.y[1])) continue
    const shape = of(mark.shape ?? 'circle', i)
    const color = of(mark.color, i)
    const paths = isOutline(shape) ? outlined : filled
    let path = paths.get(color)
    if (!path) paths.set(color, (path = new Path2D()))
    shapePath(path, shape, x(vx), y(vy), radius)
    count += 1
  }
  const halo = count < 5000 && radius >= 3
  ctx.lineJoin = 'round'
  for (const [color, path] of filled) {
    if (halo) {
      ctx.strokeStyle = ink.surface
      ctx.lineWidth = 2.5
      ctx.stroke(path)
    }
    ctx.fillStyle = color
    ctx.fill(path)
  }
  for (const [color, path] of outlined) {
    if (halo) {
      ctx.strokeStyle = ink.surface
      ctx.lineWidth = 5
      ctx.stroke(path)
    }
    ctx.strokeStyle = color
    ctx.lineWidth = 2
    ctx.stroke(path)
  }
}

type Tick = { value: number; label: string; at: number }

function valuesOf({ kind }: PlotAxis, domain: Domain, count: number): number[] {
  if (kind === 'service-time') return timeTicks(domain, count)
  if (kind === 'distance') return numberTicks([domain[0] / MILE, domain[1] / MILE], count).map((miles) => miles * MILE)
  return numberTicks(domain, count)
}

function labelOf({ kind }: PlotAxis, domain: Domain, value: number): string {
  if (kind === 'service-time') return formatServiceTime(value, { withSeconds: domain[1] - domain[0] < 300 })
  if (kind === 'distance') return `${Number((value / MILE).toFixed(3))} mi`
  return value.toLocaleString('en-US')
}

function ticksOf(axis: PlotAxis, domain: Domain, scale: Scale, count: number, apart: number): Tick[] {
  const raw = axis.ticks
    ? axis.ticks.filter((t) => t.value >= domain[0] && t.value <= domain[1])
    : valuesOf(axis, domain, count).map((value) => ({ value, label: axis.format?.(value) ?? labelOf(axis, domain, value) }))
  const kept: Tick[] = []
  for (const tick of raw) {
    const at = scale(tick.value)
    const last = kept.at(-1)
    if (!last || Math.abs(at - last.at) >= apart) kept.push({ ...tick, at })
  }
  return kept
}

/** The last equal value, so an axis written inline doesn't redraw the canvas on every render. */
function useSame<T>(value: T): T {
  const text = JSON.stringify(value)
  return useMemo(() => JSON.parse(text) as T, [text])
}

let measurer: CanvasRenderingContext2D | null = null
function textWidth(text: string): number {
  measurer ??= document.createElement('canvas').getContext('2d')
  if (!measurer) return text.length * 6
  measurer.font = FONT
  return measurer.measureText(text).width
}

function fitText(text: string, width: number): string {
  if (textWidth(text) <= width) return text
  let cut = text
  while (cut.length > 1 && textWidth(`${cut}…`) > width) cut = cut.slice(0, -1)
  return `${cut.trimEnd()}…`
}

/** Zoom a domain by a factor about a value, kept inside the full extent. */
function zoomed([d0, d1]: Domain, [full0, full1]: Domain, factor: number, about: number): Domain {
  const full = full1 - full0
  const span = clamp((d1 - d0) * factor, full / 2000, full)
  const share = d1 === d0 ? 0.5 : (about - d0) / (d1 - d0)
  const from = clamp(about - share * span, full0, full1 - span)
  return [from, from + span]
}

function shifted([d0, d1]: Domain, [full0, full1]: Domain, by: number): Domain {
  const from = clamp(d0 + by, full0, full1 - (d1 - d0))
  return [from, from + d1 - d0]
}

/**
 * A canvas chart for tens of thousands of points: lines, points, rules and bands on one pair of axes.
 * Drag pans, ctrl or ⌘ and wheel zooms (plain wheel too once it has focus), pinch zooms, double-click
 * resets. Arrow keys walk a line's points, `+`, `-` and `0` zoom, Enter clicks.
 */
export function Plot(props: Props) {
  const { label, x: xAxis, y: yAxis, marks, height: fixedHeight, zoom = 'x', cursor, gutter, tooltip, onClick, onHover, onView } = props
  const root = useRef<HTMLDivElement>(null)
  const canvas = useRef<HTMLCanvasElement>(null)
  const { width, height } = useSize(root)
  const [ownView, setOwnView] = useState<PlotView>()
  const [hit, setHit] = useState<PlotHit | null>(null)
  const pointers = useRef(new Map<number, { x: number; y: number }>())
  const moved = useRef(0)

  const [fullX0, fullX1] = xAxis.domain
  const [fullY0, fullY1] = yAxis.domain
  const full = useMemo<PlotView>(() => ({ x: [fullX0, fullX1], y: [fullY0, fullY1] }), [fullX0, fullX1, fullY0, fullY1])
  const view = (onView ? props.view : ownView) ?? full
  const isZoomed = view !== full

  const plotHeight = Math.max(0, height - TOP - BOTTOM)
  const y = useMemo(() => linear(view.y, [TOP + plotHeight, TOP]), [view, plotHeight])
  const yTicks = useSame(ticksOf(yAxis, view.y, y, Math.max(2, plotHeight / 44), 15))
  const left = gutter ?? Math.min(width * 0.3, 14 + Math.max(24, ...yTicks.map((t) => textWidth(t.label))))
  const plotWidth = Math.max(0, width - left - RIGHT)
  const x = useMemo(() => linear(view.x, [left, left + plotWidth]), [view, left, plotWidth])
  const xTicks = useSame(ticksOf(xAxis, view.x, x, Math.max(2, plotWidth / 80), 48))
  const index = useMemo(() => buildIndex(marks), [marks])

  const setView = useCallback(
    (next: PlotView | undefined) => {
      const whole = next && next.x[0] <= full.x[0] && next.x[1] >= full.x[1] && next.y[0] <= full.y[0] && next.y[1] >= full.y[1]
      const value = whole ? undefined : next
      if (onView) onView(value)
      else setOwnView(value)
    },
    [full, onView],
  )

  const zoomAt = (factor: number, px = left + plotWidth / 2, py = TOP + plotHeight / 2) => {
    if (zoom === 'none') return
    setView({
      x: zoomed(view.x, full.x, factor, x.invert(px)),
      y: zoom === 'xy' ? zoomed(view.y, full.y, factor, y.invert(py)) : view.y,
    })
  }
  const panBy = (dx: number, dy: number) => {
    if (zoom === 'none' || !isZoomed) return
    setView({
      x: shifted(view.x, full.x, view.x[0] - x.invert(left + dx)),
      y: zoom === 'xy' ? shifted(view.y, full.y, view.y[1] - y.invert(TOP + dy)) : view.y,
    })
  }

  useLayoutEffect(() => {
    const element = canvas.current
    const ctx = element?.getContext('2d')
    if (!element || !ctx || plotWidth <= 0 || plotHeight <= 0) return
    const ratio = window.devicePixelRatio || 1
    element.width = Math.round(width * ratio)
    element.height = Math.round(height * ratio)
    ctx.scale(ratio, ratio)
    ctx.clearRect(0, 0, width, height)
    ctx.font = FONT
    ctx.lineWidth = 1

    ctx.strokeStyle = ink.grid
    ctx.fillStyle = ink.muted
    ctx.textBaseline = 'middle'
    ctx.textAlign = 'right'
    ctx.beginPath()
    for (const tick of yTicks) {
      ctx.moveTo(left, Math.round(tick.at) + 0.5)
      ctx.lineTo(left + plotWidth, Math.round(tick.at) + 0.5)
      ctx.fillText(fitText(tick.label, left - 12), left - 8, tick.at)
    }
    ctx.textBaseline = 'top'
    ctx.textAlign = 'center'
    for (const tick of xTicks) {
      ctx.moveTo(Math.round(tick.at) + 0.5, TOP)
      ctx.lineTo(Math.round(tick.at) + 0.5, TOP + plotHeight)
      const half = textWidth(tick.label) / 2
      ctx.fillText(tick.label, clamp(tick.at, half, width - half), TOP + plotHeight + 8)
    }
    ctx.stroke()

    ctx.save()
    ctx.beginPath()
    ctx.rect(left, TOP, plotWidth, plotHeight)
    ctx.clip()
    for (const mark of marks) {
      ctx.globalAlpha = 'dim' in mark && mark.dim ? 0.18 : 1
      if (mark.type === 'line') drawLine(ctx, mark, x, y, view)
      else if (mark.type === 'points') drawPoints(ctx, mark, x, y, view)
      else if (mark.type === 'draw') {
        ctx.save()
        mark.draw(ctx, { x, y })
        ctx.restore()
      } else if (mark.type === 'band') {
        ctx.fillStyle = mark.color
        ctx.globalAlpha = 0.12
        if (mark.axis === 'x') ctx.fillRect(x(mark.from), TOP, x(mark.to) - x(mark.from), plotHeight)
        else ctx.fillRect(left, y(mark.to), plotWidth, y(mark.from) - y(mark.to))
      } else {
        const at = Math.round(mark.axis === 'x' ? x(mark.at) : y(mark.at)) + 0.5
        ctx.strokeStyle = ink.muted
        ctx.lineWidth = 1.5
        ctx.setLineDash([6, 4])
        ctx.beginPath()
        ctx.moveTo(mark.axis === 'x' ? at : left, mark.axis === 'x' ? TOP : at)
        ctx.lineTo(mark.axis === 'x' ? at : left + plotWidth, mark.axis === 'x' ? TOP + plotHeight : at)
        ctx.stroke()
        ctx.setLineDash([])
      }
    }
    ctx.globalAlpha = 1
    ctx.textBaseline = 'top'
    for (const mark of marks) {
      if ((mark.type !== 'rule' && mark.type !== 'band') || !mark.label) continue
      const from = mark.type === 'rule' ? mark.at : mark.axis === 'x' ? mark.from : mark.to
      const onX = mark.axis === 'x'
      ctx.textAlign = onX ? 'left' : 'right'
      const at = onX ? ([x(from) + 5, TOP + 4] as const) : ([left + plotWidth - 4, y(from) + 4] as const)
      ctx.strokeStyle = ink.surface
      ctx.lineWidth = 3
      ctx.strokeText(mark.label, ...at)
      ctx.fillStyle = ink.muted
      ctx.fillText(mark.label, ...at)
    }
    ctx.restore()

    ctx.strokeStyle = ink.axis
    ctx.lineWidth = 1
    ctx.beginPath()
    ctx.moveTo(left, TOP + plotHeight + 0.5)
    ctx.lineTo(left + plotWidth, TOP + plotHeight + 0.5)
    ctx.stroke()
  }, [marks, view, x, y, xTicks, yTicks, left, plotWidth, plotHeight, width, height])

  const wheel = useRef<(event: WheelEvent) => void>(undefined)
  useEffect(() => {
    wheel.current = (event) => {
      const element = root.current
      if (!element || zoom === 'none') return
      if (!event.ctrlKey && !event.metaKey && !element.contains(document.activeElement)) return
      event.preventDefault()
      const box = element.getBoundingClientRect()
      if (event.shiftKey || Math.abs(event.deltaX) > Math.abs(event.deltaY)) panBy(-(event.deltaX || event.deltaY), 0)
      else zoomAt(Math.exp(clamp(event.deltaY, -80, 80) * (event.ctrlKey ? 0.01 : 0.004)), event.clientX - box.left, event.clientY - box.top)
    }
  })
  useEffect(() => {
    const element = root.current
    const listener = (event: WheelEvent) => wheel.current?.(event)
    element?.addEventListener('wheel', listener, { passive: false })
    return () => element?.removeEventListener('wheel', listener)
  }, [])

  const local = (event: PointerEvent) => {
    const box = root.current!.getBoundingClientRect()
    return { x: event.clientX - box.left, y: event.clientY - box.top }
  }
  const isInside = (at: { x: number; y: number }) =>
    at.x >= left && at.x <= left + plotWidth && at.y >= TOP && at.y <= TOP + plotHeight

  const leave = () => {
    setHit(null)
    onHover?.(null, null)
  }

  const onPointerDown = (event: PointerEvent<HTMLCanvasElement>) => {
    event.currentTarget.setPointerCapture(event.pointerId)
    pointers.current.set(event.pointerId, local(event))
    if (pointers.current.size === 1) moved.current = 0
  }
  const onPointerMove = (event: PointerEvent) => {
    const at = local(event)
    const before = pointers.current.get(event.pointerId)
    if (before) {
      const others = [...pointers.current].filter(([id]) => id !== event.pointerId).map(([, p]) => p)
      pointers.current.set(event.pointerId, at)
      moved.current += Math.abs(at.x - before.x) + Math.abs(at.y - before.y)
      const other = others[0]
      if (other) {
        const was = Math.hypot(before.x - other.x, before.y - other.y)
        const now = Math.hypot(at.x - other.x, at.y - other.y)
        if (was > 0 && now > 0) zoomAt(was / now, (at.x + other.x) / 2, (at.y + other.y) / 2)
      } else if (moved.current > 4) panBy(at.x - before.x, at.y - before.y)
      if (moved.current > 4) return leave()
    }
    if (!isInside(at)) return leave()
    const found = nearest(index, marks, x, y, at.x, at.y)
    setHit(found)
    onHover?.(found, { x: x.invert(at.x), y: y.invert(at.y) })
  }
  const onPointerUp = (event: PointerEvent) => {
    pointers.current.delete(event.pointerId)
    const at = local(event)
    if (moved.current > 4 || pointers.current.size > 0 || !isInside(at)) return
    const found = nearest(index, marks, x, y, at.x, at.y)
    setHit(found)
    onClick?.(found, { x: x.invert(at.x), y: y.invert(at.y) })
  }

  const onKeyDown = (event: KeyboardEvent) => {
    if (event.target !== event.currentTarget) return
    const step = { ArrowRight: 1, ArrowLeft: -1 }[event.key]
    if (step) {
      event.preventDefault()
      const mark = marks.find((m) => m.id === hit?.id) ?? marks.find((m) => (m.type === 'line' || m.type === 'points') && m.hit !== false)
      if (!mark || (mark.type !== 'line' && mark.type !== 'points')) return
      let next = hit ? hit.index + step : step > 0 ? 0 : mark.x.length - 1
      while (Number.isNaN((mark.x[next] ?? 0) + (mark.y[next] ?? 0))) next += step
      if (next >= 0 && next < mark.x.length) {
        const found = { id: mark.id, index: next, x: mark.x[next]!, y: mark.y[next]! }
        setHit(found)
        onHover?.(found, found)
      }
    } else if (event.key === '+' || event.key === '=') zoomAt(0.6)
    else if (event.key === '-') zoomAt(1 / 0.6)
    else if (event.key === '0') setView(undefined)
    else if (event.key === 'Enter' && hit) onClick?.(hit, hit)
    else if (event.key === 'Escape' && hit) {
      event.stopPropagation()
      leave()
    }
  }

  const hitAt = hit && { x: x(hit.x), y: y(hit.y) }
  const showHit = hitAt && isInside(hitAt)
  const cursorAt = cursor === undefined ? undefined : x(cursor)

  return (
    <div className="plot" style={{ height: fixedHeight ?? '100%' }}>
      {(yAxis.label || xAxis.label || zoom !== 'none') && (
        <div className="plot-labels">
          {yAxis.label && <span>↑ {yAxis.label}</span>}
          {xAxis.label && <span>→ {xAxis.label}</span>}
          {zoom !== 'none' && (
            <div className="plot-zoom">
              <button type="button" aria-label="Zoom in" onClick={() => zoomAt(0.6)}>
                <Plus size={14} aria-hidden />
              </button>
              <button type="button" aria-label="Zoom out" disabled={!isZoomed} onClick={() => zoomAt(1 / 0.6)}>
                <Minus size={14} aria-hidden />
              </button>
              <button type="button" aria-label="Reset zoom" disabled={!isZoomed} onClick={() => setView(undefined)}>
                <RotateCcw size={13} aria-hidden />
              </button>
            </div>
          )}
        </div>
      )}
      <div
        ref={root}
        className="plot-area"
        role="application"
        aria-label={`${label}. Arrow keys read the points.`}
        tabIndex={0}
        onKeyDown={onKeyDown}
        onBlur={leave}
      >
        <canvas
          ref={canvas}
          // A swipe over a chart in a scrolling page scrolls the page, until the chart is zoomed and can pan.
          style={{ touchAction: zoom === 'xy' && (isZoomed || fixedHeight === undefined) ? 'none' : 'pan-y' }}
          data-clickable={onClick && hit ? true : undefined}
          onPointerDown={onPointerDown}
          onPointerMove={onPointerMove}
          onPointerUp={onPointerUp}
          onPointerCancel={(event) => pointers.current.delete(event.pointerId)}
          onPointerLeave={(event) => event.pointerType === 'mouse' && leave()}
          onDoubleClick={() => setView(undefined)}
        />
        {cursorAt !== undefined && cursorAt >= left && cursorAt <= left + plotWidth && (
          <div className="plot-cursor" style={{ transform: `translateX(${cursorAt}px)`, top: TOP, height: plotHeight }} />
        )}
        {showHit && (
          <>
            <div className="plot-cross" style={{ transform: `translateX(${hitAt.x}px)`, top: TOP, height: plotHeight }} />
            <div className="plot-hit" style={{ transform: `translate(${hitAt.x}px, ${hitAt.y}px)` }} />
          </>
        )}
      </div>
      {showHit && tooltip && (
        <Tooltip x={hitAt.x} y={hitAt.y} within={root}>
          {tooltip(hit)}
        </Tooltip>
      )}
    </div>
  )
}
