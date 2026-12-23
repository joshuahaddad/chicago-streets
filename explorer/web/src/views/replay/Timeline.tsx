import { type PointerEvent, useMemo, useRef, useState } from 'react'
import { TimeAxis } from '@/chart/TimeSlider'
import { useSize } from '@/lib/dom'
import { formatNumber } from '@/lib/format'
import { type Domain, clamp, linear } from '@/lib/scale'
import { formatServiceTime } from '@/lib/time'
import { heatRamp, ink } from '@/lib/tokens'
import { Tooltip, TooltipRows } from '@/ui/Tooltip'
import { clock, useClock } from './clock.ts'
import type { Timeline as Counts } from './data.ts'
import { outagesIn } from './outages.ts'
import styles from './replay.module.css'

const INSET = 8
const HEIGHT = 58
const TOP = 10
/** An outage is drawn at least this wide: a minute of the day is under a pixel. */
const OUTAGE_PX = 7

export const REPORTING_COLOR = heatRamp[3]
export const QUIET_COLOR = ink.muted

export const countsAt = (counts: Counts, s: number) => {
  const i = clamp(Math.floor((s - counts.from) / counts.step), 0, counts.reporting.length - 1)
  return { reporting: counts.reporting[i]!, quiet: counts.quiet[i]! }
}

function Playhead({ x }: { x: (s: number) => number }) {
  const { s } = useClock()
  return <div className={styles.playhead} style={{ transform: `translateX(${x(s)}px)` }} />
}

/** The day as a scrubber: how many buses were reporting, with the silent ones on top. A cap marks each outage. */
export function Timeline({ counts, domain, run }: { counts: Counts; domain: Domain; run?: Domain | undefined }) {
  const ref = useRef<HTMLDivElement>(null)
  const { width } = useSize(ref)
  const [hover, setHover] = useState<{ x: number; y: number; s: number }>()
  const x = useMemo(() => linear(domain, [INSET, Math.max(INSET + 1, width - INSET)]), [domain, width])

  const drawn = useMemo(() => {
    const most = Math.max(1, ...counts.reporting.map((n, i) => n + counts.quiet[i]!))
    const y = linear([0, most], [HEIGHT, TOP])
    const area = (low: (i: number) => number, high: (i: number) => number) => {
      const along = counts.reporting.map((_, i) => x(counts.from + i * counts.step).toFixed(1))
      const top = along.map((at, i) => `${at},${y(high(i)).toFixed(1)}`)
      const bottom = along.map((at, i) => `${at},${y(low(i)).toFixed(1)}`).toReversed()
      return `M${top.join('L')}L${bottom.join('L')}Z`
    }
    return {
      most,
      reporting: area(() => 0, (i) => counts.reporting[i]!),
      quiet: area((i) => counts.reporting[i]!, (i) => counts.reporting[i]! + counts.quiet[i]!),
      outages: outagesIn(counts).map((outage) => {
        const wide = Math.max(OUTAGE_PX, x(outage.to) - x(outage.from))
        const all = countsAt(counts, outage.from)
        const top = y(all.reporting + all.quiet)
        return { ...outage, left: (x(outage.from) + x(outage.to) - wide) / 2, wide, top, height: (HEIGHT - top) * outage.share }
      }),
    }
  }, [counts, x])

  const secondsAt = (event: PointerEvent) => {
    const box = ref.current!.getBoundingClientRect()
    return clamp(Math.round(x.invert(event.clientX - box.left)), domain[0], domain[1])
  }
  const at = hover && countsAt(counts, hover.s)

  return (
    <div className={styles.timeline}>
      <div
        ref={ref}
        className={styles.strip}
        onPointerDown={(event) => {
          event.currentTarget.setPointerCapture(event.pointerId)
          clock.set({ s: secondsAt(event) })
        }}
        onPointerMove={(event) => {
          const s = secondsAt(event)
          if (event.buttons & 1) clock.set({ s })
          const box = event.currentTarget.getBoundingClientRect()
          setHover({ x: event.clientX - box.left, y: -14, s })
        }}
        onPointerLeave={() => setHover(undefined)}
      >
        <svg width={width} height={HEIGHT} aria-hidden>
          <path d={drawn.reporting} fill={REPORTING_COLOR} />
          <path d={drawn.quiet} fill={QUIET_COLOR} />
          {drawn.outages.map(({ from, left, wide, top, height }) => (
            <g key={from} fill={QUIET_COLOR}>
              <rect x={left} y={top} width={wide} height={height} />
              <rect x={left - 2} y={0} width={wide + 4} height={4} />
            </g>
          ))}
          <line x1={INSET} x2={width - INSET} y1={HEIGHT - 0.5} y2={HEIGHT - 0.5} stroke={ink.axis} />
          {run && (
            <rect x={x(run[0])} width={Math.max(2, x(run[1]) - x(run[0]))} y={HEIGHT - 3} height={3} fill={ink.selected} />
          )}
        </svg>
        <span className={styles.most}>{formatNumber(drawn.most)} buses at most</span>
        <Playhead x={x} />
      </div>
      <TimeAxis domain={domain} />
      {hover && at && (
        <Tooltip x={hover.x} y={hover.y} within={ref}>
          <TooltipRows
            title={formatServiceTime(hover.s)}
            rows={[
              { label: 'reporting', value: formatNumber(at.reporting), color: REPORTING_COLOR },
              { label: 'silent', value: formatNumber(at.quiet), color: QUIET_COLOR },
            ]}
          />
        </Tooltip>
      )}
    </div>
  )
}
