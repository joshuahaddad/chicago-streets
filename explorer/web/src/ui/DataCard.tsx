import type { ReactNode } from 'react'
import { MISSING, formatDelay, formatDuration, formatNumber, formatSpeed } from '@/lib/format'
import type { PingFacts } from '@/lib/ping'
import { formatClock } from '@/lib/time'
import { bracketColor, delayColor, verdictStyle } from '@/lib/tokens'
import { Mark } from './Legend'

function DataCard({ title, fields }: { title?: string | undefined; fields: Record<string, ReactNode> }) {
  return (
    <div className="data-card">
      {title && <strong>{title}</strong>}
      <dl>
        {Object.entries(fields).map(([label, value]) => (
          <div key={label}>
            <dt>{label}</dt>
            <dd>{value}</dd>
          </div>
        ))}
      </dl>
    </div>
  )
}

const clock = (at: number | null | undefined) => (at === null || at === undefined ? MISSING : formatClock(at, { withSeconds: true }))
const feet = (n: number | null) => (n === null ? MISSING : `${formatNumber(n)} ft`)

/** A ping, with the same fields whatever its verdict. `title` names its run where the view shows many. */
export function PingCard({ ping, title }: { ping: PingFacts; title?: string }) {
  const style = verdictStyle[ping.verdict]
  return (
    <DataCard
      title={title}
      fields={{
        'Ping Time': clock(ping.at),
        Status: (
          <span className="fact-mark">
            <Mark {...style} /> {style.label}
          </span>
        ),
        'Current Position': feet(ping.pdist),
        'Last Position': feet(ping.last),
        'Dist Traveled': feet(ping.feet),
        mph: formatSpeed(ping.mph),
      }}
    />
  )
}

type Label = {
  scheduled_at: number | null
  departed_at: number | null
  delay_s: number | null
  bracket_s: number | null
  withdrawn: boolean | null
}

const colored = (value: number | null | undefined, format: (n: number | null | undefined) => string, color: (n: number) => string) => (
  <span className="fact-mark">
    {typeof value === 'number' && <Mark color={color(value)} size={10} />} {format(value)}
  </span>
)

/** A stop's label, headed by the stop's name. Without a label it has the same fields. */
export function LabelCard({ stop, label }: { stop: string; label: Label | undefined }) {
  const departed = clock(label?.departed_at)
  return (
    <DataCard
      title={stop}
      fields={{
        Scheduled: clock(label?.scheduled_at),
        Departed:
          typeof label?.departed_at !== 'number' ? (
            'No label'
          ) : label.withdrawn ? (
            <>
              <s className="muted">{departed}</s> withdrawn
            </>
          ) : (
            departed
          ),
        Delay: colored(label?.delay_s, formatDelay, delayColor),
        Bracket: colored(label?.bracket_s, formatDuration, bracketColor),
      }}
    />
  )
}
