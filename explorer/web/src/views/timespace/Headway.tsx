import { useMemo } from 'react'
import { Plot, type PlotMark, type PlotView } from '@/chart/Plot'
import { formatDuration } from '@/lib/format'
import type { Domain } from '@/lib/scale'
import { formatServiceTime } from '@/lib/time'
import { heatRamp, ink } from '@/lib/tokens'
import { TooltipRows } from '@/ui/Tooltip'
import { BUNCHED_COLOR, GAP_COLOR, GUTTER, wash } from './look'
import { BREAK_S, type StopWaits, type Wait, isBunched, isLongGap } from './model'

type Props = {
  stop: StopWaits
  name: string
  domain: Domain
  view: Domain
  onView: (view: PlotView | undefined) => void
  chosenRun: string | undefined
  onRun: (id: string) => void
  holes: { from: number; to: number }[]
}

const colorOf = (wait: Wait) => (isBunched(wait) ? BUNCHED_COLOR : isLongGap(wait) ? GAP_COLOR : heatRamp[3])

/** The waits at one stop: a block a wait, as wide and as tall as it was long, with the timetable's drawn over them. */
export function Headway({ stop, name, domain, view, onView, chosenRun, onRun, holes }: Props) {
  const waits = useMemo(() => stop.waits.filter((wait) => wait.to - wait.from < BREAK_S), [stop])
  const top = useMemo(() => {
    const shown = waits.filter((w) => w.to > view[0] && w.from < view[1]).map((w) => (w.to - w.from) / 60)
    return Math.max(15, Math.ceil(Math.max(0, ...shown) / 5) * 5)
  }, [waits, view])
  const marks = useMemo<PlotMark[]>(
    () => [
      ...holes.map((hole): PlotMark => ({ type: 'band', id: `hole ${hole.from}`, axis: 'x', from: hole.from, to: hole.to, color: ink.muted })),
      {
        type: 'draw',
        id: 'blocks',
        draw: (ctx, { x, y }) => {
          for (const wait of waits) {
            const unsure = wait.inHole || wait.unseen > 0
            const left = x(wait.from)
            const width = Math.max(1.5, x(wait.to) - left - 1)
            const up = y((wait.to - wait.from) / 60)
            ctx.fillStyle = wash(colorOf(wait), unsure ? 0 : isLongGap(wait) ? 0.55 : 0.6)
            ctx.fillRect(left, up, width, y(0) - up)
            if (unsure || wait.bus.id === chosenRun) {
              ctx.strokeStyle = unsure ? ink.muted : ink.selected
              ctx.lineWidth = unsure ? 1 : 2
              ctx.setLineDash(unsure ? [2, 3] : [])
              ctx.strokeRect(left + 0.5, up + 0.5, width, y(0) - up)
              ctx.setLineDash([])
            }
          }
          ctx.strokeStyle = ink.text
          ctx.lineWidth = 1.5
          ctx.beginPath()
          for (let i = 1; i < stop.due.length; i++) {
            const from = stop.due[i - 1]!
            const to = stop.due[i]!
            if (to - from >= BREAK_S) continue
            ctx.moveTo(x(from), y((to - from) / 60))
            ctx.lineTo(x(to), y((to - from) / 60))
          }
          ctx.stroke()
        },
      },
      {
        type: 'points',
        id: 'waits',
        x: waits.map((w) => (w.from + w.to) / 2),
        y: waits.map((w) => (w.to - w.from) / 60),
        color: 'transparent',
        size: 1,
      },
    ],
    [waits, stop, chosenRun, holes],
  )
  return (
    <Plot
      label={`Minutes between buses at ${name}`}
      gutter={GUTTER}
      x={{ domain, kind: 'service-time' }}
      y={{ domain: [0, top], label: 'Minutes between buses. Black line: timetable. Dashed: unsure', format: (m) => `${m} min` }}
      marks={marks}
      view={useMemo(() => (view === domain ? undefined : { x: view, y: [0, top] as const }), [view, domain, top])}
      onView={onView}
      onClick={(hit) => hit && onRun(waits[hit.index]!.bus.id)}
      tooltip={({ index }) => {
        const wait = waits[index]!
        return (
          <>
            <TooltipRows
              title={`${formatServiceTime(wait.from)} to ${formatServiceTime(wait.to)}`}
              rows={[
                { label: 'between buses', value: formatDuration(wait.to - wait.from) },
                { label: 'scheduled then', value: formatDuration(wait.scheduled) },
                { label: 'bus that ended it', value: wait.bus.id.split('/')[0] },
              ]}
            />
            {wait.inHole && <p>A hole in the data falls inside it.</p>}
            {wait.unseen > 0 && <p>{wait.unseen === 1 ? 'A bus' : `${wait.unseen} buses`} due about then ran, but has no time at this stop.</p>}
          </>
        )
      }}
    />
  )
}
