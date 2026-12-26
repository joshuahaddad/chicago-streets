import type { PlotMark } from '@/chart/Plot'
import { type Scale, clamp } from '@/lib/scale'
import { formatDelay, formatDuration } from '@/lib/format'
import { bracketColor, delayColor, ink, verdictStyle } from '@/lib/tokens'
import { LONG_S, type Model, type Ping, type Stop, isLabelled, stopKey } from './model'

/** The width of the stop names, left of the plot. */
export const GUTTER = 164

type Ctx = CanvasRenderingContext2D
type Scales = { x: Scale; y: Scale }

const line = (ctx: Ctx, ...points: [number, number][]) => {
  ctx.beginPath()
  points.forEach(([x, y], i) => (i ? ctx.lineTo(x, y) : ctx.moveTo(x, y)))
  ctx.stroke()
}

/** Text with an outline of the background, so a line behind it doesn't cross it out. */
export const halo = (ctx: Ctx, text: string, x: number, y: number) => {
  ctx.strokeStyle = ink.surface
  ctx.lineWidth = 4
  ctx.lineJoin = 'round'
  ctx.strokeText(text, x, y)
  ctx.fillText(text, x, y)
}

/** A stop's times on the chart: the bracket as a span, the departure as a tick, the arrival joined to it. */
function drawLabel(ctx: Ctx, { x, y }: Scales, model: Model, stop: Stop, tall: number, wide = 2) {
  if (stop.departed_at === null || stop.along === null) return
  const at = y(stop.along)
  const left = x(model.sec(stop.departed_at))
  if (stop.withdrawn) {
    ctx.strokeStyle = ink.muted
    ctx.fillStyle = ink.surface
    ctx.lineWidth = 1.25
    ctx.beginPath()
    ctx.rect(left - 2.5, at - tall, 5, tall * 2)
    ctx.fill()
    ctx.stroke()
    return
  }
  ctx.strokeStyle = ink.text
  if (stop.arrived_at !== null && stop.departed_at - stop.arrived_at > 1000) {
    const arrived = x(model.sec(stop.arrived_at))
    ctx.lineWidth = 1.25
    line(ctx, [arrived, at], [left, at])
    line(ctx, [arrived, at - tall * 0.6], [arrived, at + tall * 0.6])
  }
  ctx.lineWidth = wide
  line(ctx, [left, at - tall], [left, at + tall])
}

const drawBracket = (ctx: Ctx, { x, y }: Scales, model: Model, stop: Stop, width: number) => {
  if (stop.from_ping === null || stop.to_ping === null || stop.along === null) return
  ctx.strokeStyle = bracketColor(stop.bracket_s)
  ctx.lineWidth = width
  line(ctx, [x(model.sec(stop.from_ping)), y(stop.along)], [x(model.sec(stop.to_ping)), y(stop.along)])
}

/** Everything about the run that doesn't change with what is pointed at. */
export function runMarks(model: Model): PlotMark[] {
  const { kept, pings, sec, silences, stops, stretches } = model
  const placed = stops.filter((s) => s.along !== null)
  const labelled = placed.filter((s) => s.departed_at !== null)
  /** The px from one stop to the next, on average. */
  const apart = (y: Scale) => Math.abs(y(model.y[0]) - y(model.y[1])) / Math.max(1, placed.length)
  return [
    ...silences.map(({ from, to }, i): PlotMark => ({
      type: 'band',
      id: `silence-${i}`,
      axis: 'x',
      from,
      to,
      color: ink.muted,
    })),
    {
      type: 'draw',
      id: 'stops',
      draw: (ctx, { y }) => {
        ctx.strokeStyle = ink.grid
        ctx.lineWidth = 1
        if (apart(y) < 6) return // The axis has a line for each stop it names, and more would be a grey wash.
        for (const stop of placed) line(ctx, [GUTTER, y(stop.along!)], [ctx.canvas.clientWidth, y(stop.along!)])
      },
    },
    ...stretches.slice(1).map((stretch, i): PlotMark => ({
      type: 'rule',
      id: `stretch-${i}`,
      axis: 'y',
      at: placed.find((s) => s.stretch === i + 1)?.along ?? stretch.offset,
      label: `↑ pattern ${stretch.pid}`,
    })),
    {
      type: 'draw',
      id: 'brackets',
      draw: (ctx, scales) => labelled.forEach((stop) => drawBracket(ctx, scales, model, stop, clamp(apart(scales.y) * 0.55, 1.5, 4))),
    },
    {
      type: 'draw',
      id: 'schedule',
      draw: (ctx, { x, y }) => {
        ctx.strokeStyle = ink.muted
        ctx.lineWidth = 1.5
        ctx.setLineDash([2, 4])
        ctx.beginPath()
        let last: Stop | undefined
        for (const stop of placed) {
          if (stop.scheduled_at === null) continue
          const at = [x(sec(stop.scheduled_at)), y(stop.along!)] as const
          if (last && last.stretch === stop.stretch) ctx.lineTo(...at)
          else ctx.moveTo(...at)
          last = stop
        }
        ctx.stroke()
      },
    },
    {
      type: 'draw',
      id: 'silence-labels',
      draw: (ctx, { x }) => {
        ctx.textBaseline = 'top'
        ctx.textAlign = 'left'
        ctx.fillStyle = ink.muted
        for (const { from, to } of silences) {
          const text = [`${formatDuration(Math.round((to - from) / 60) * 60)} silent`, formatDuration(Math.round((to - from) / 60) * 60)]
          const start = Math.max(x(from), GUTTER)
          const said = text.find((t) => ctx.measureText(t).width + 10 < Math.min(x(to), ctx.canvas.clientWidth) - start)
          if (said) halo(ctx, said, start + 5, 15)
        }
      },
    },
    {
      type: 'draw',
      id: 'path',
      draw: (ctx, { x, y }) => {
        ctx.strokeStyle = verdictStyle.kept.color
        ctx.lineJoin = 'round'
        for (const [i, b] of kept.entries()) {
          const a = kept[i - 1]
          if (!a || stretches[a.stretch]!.track !== stretches[b.stretch]!.track) continue
          const unheard = b.tmstmp - a.tmstmp >= LONG_S * 1000
          ctx.lineWidth = unheard ? 1.5 : 2
          ctx.setLineDash(unheard ? [2, 4] : [])
          line(ctx, [x(sec(a.tmstmp)), y(a.along)], [x(sec(b.tmstmp)), y(b.along)])
        }
      },
    },
    {
      type: 'points',
      id: 'pings',
      x: pings.map((p) => sec(p.tmstmp)),
      y: pings.map((p) => p.along),
      color: (i) => verdictStyle[pings[i]!.verdict].color,
      shape: (i) => verdictStyle[pings[i]!.verdict].shape,
      size: 7,
    },
    {
      type: 'draw',
      id: 'labels',
      draw: (ctx, scales) => labelled.forEach((stop) => drawLabel(ctx, scales, model, stop, apart(scales.y) < 7 ? 3 : 4, apart(scales.y) < 7 ? 1.25 : 2)),
    },
    {
      type: 'points',
      id: 'departures',
      x: stops.map((s) => (s.departed_at === null ? Number.NaN : sec(s.departed_at))),
      y: stops.map((s) => s.along ?? Number.NaN),
      color: ink.text,
      size: 0,
    },
  ]
}

/** The pinned or pointed-at stop: its level line, its bracket, and its delay as the distance from the schedule. */
function stopHighlight(model: Model, stop: Stop): PlotMark {
  return {
    type: 'draw',
    id: 'stop-highlight',
    draw: (ctx, scales) => {
      if (stop.along === null) return
      const { x, y } = scales
      const at = y(stop.along)
      ctx.strokeStyle = ink.selected
      ctx.lineWidth = 1
      line(ctx, [GUTTER, at], [ctx.canvas.clientWidth, at])
      ctx.textBaseline = 'bottom'
      if (stop.departed_at === null) {
        ctx.fillStyle = ink.text
        ctx.textAlign = 'left'
        halo(ctx, `${stop.stpnm}: no label`, GUTTER + 8, at - 5)
        return
      }
      const left = x(model.sec(stop.departed_at))
      drawBracket(ctx, scales, model, stop, 8)
      if (stop.scheduled_at !== null) {
        const due = x(model.sec(stop.scheduled_at))
        ctx.strokeStyle = delayColor(stop.delay_s)
        ctx.lineWidth = 3
        line(ctx, [due, at], [left, at])
        ctx.strokeStyle = ink.muted
        ctx.lineWidth = 2
        line(ctx, [due, at - 7], [due, at + 7])
        drawBracket(ctx, scales, model, stop, 4)
      }
      drawLabel(ctx, scales, model, stop, 8)
      ctx.fillStyle = ink.text
      const onRight = left - GUTTER > (ctx.canvas.clientWidth - GUTTER) / 2
      ctx.textAlign = onRight ? 'right' : 'left'
      const said = isLabelled(stop) ? (stop.delay_s === null ? 'no schedule' : formatDelay(stop.delay_s)) : 'withdrawn'
      halo(ctx, `${stop.stpnm}: ${said}`, left + (onRight ? -12 : 12), at - 8)
    },
  }
}

/** The pinned or pointed-at ping, joined to the ping it was judged by. */
function pingHighlight(model: Model, ping: Ping): PlotMark {
  return {
    type: 'draw',
    id: 'ping-highlight',
    draw: (ctx, { x, y }) => {
      const at = [x(model.sec(ping.tmstmp)), y(ping.along)] as [number, number]
      const judge = ping.verdict === 'kept' ? undefined : model.pings.find((p) => p.tmstmp === ping.against)
      ctx.strokeStyle = ink.selected
      ctx.lineWidth = 1.5
      if (judge) {
        ctx.setLineDash([4, 3])
        line(ctx, [x(model.sec(judge.tmstmp)), y(judge.along)], at)
        ctx.setLineDash([])
      }
      ctx.lineWidth = 2
      ctx.beginPath()
      ctx.arc(...at, 8, 0, Math.PI * 2)
      ctx.stroke()
    },
  }
}

const unique = <T, K>(items: (T | undefined)[], key: (item: T) => K) => [
  ...new Map(items.flatMap((item) => (item === undefined ? [] : [[key(item), item] as const]))).values(),
]

export function highlightMarks(model: Model, pings: (Ping | undefined)[], stops: (Stop | undefined)[]): PlotMark[] {
  return [
    ...unique(stops, stopKey).map((stop) => stopHighlight(model, stop)),
    ...unique(pings, (p) => p.tmstmp).map((ping) => pingHighlight(model, ping)),
  ]
}
