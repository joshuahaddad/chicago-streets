import { useRef } from 'react'
import { useSize } from '@/lib/dom'
import type { Domain } from '@/lib/scale'
import { formatServiceTime, timeTicks } from '@/lib/time'

const INSET = 8

/** Clock ticks under a strip of time, in seconds of the service day. */
export function TimeAxis({ domain }: { domain: Domain }) {
  const ref = useRef<HTMLDivElement>(null)
  const { width } = useSize(ref)
  const span = domain[1] - domain[0]
  return (
    <div ref={ref} className="time-axis" aria-hidden>
      {width > 0 &&
        timeTicks(domain, Math.max(2, width / 72)).map((t) => {
          const at = INSET + ((t - domain[0]) / span) * (width - 2 * INSET)
          return at < 18 || at > width - 18 ? null : (
            <span key={t} style={{ left: at }}>
              {formatServiceTime(t, { withSeconds: span < 300 })}
            </span>
          )
        })}
    </div>
  )
}

type Props = {
  label: string
  domain: Domain
  value: number
  /** Called for every step of a drag: write it to the URL with `{ replace: true }`. */
  onChange: (seconds: number) => void
  step?: number
}

/** A scrubber over part of a service day, in seconds, with its clock underneath. */
export function TimeSlider({ label, domain, value, onChange, step = 1 }: Props) {
  return (
    <div className="time-slider">
      <input
        type="range"
        aria-label={label}
        aria-valuetext={formatServiceTime(value, { withSeconds: true })}
        min={domain[0]}
        max={domain[1]}
        step={step}
        value={value}
        onChange={(event) => onChange(Number(event.target.value))}
      />
      <TimeAxis domain={domain} />
    </div>
  )
}
