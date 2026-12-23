import { X } from 'lucide-react'
import { formatDistance, formatDuration, formatSpeed } from '@/lib/format'
import { formatClock, formatDay, formatServiceTime } from '@/lib/time'
import type { Pattern } from '@/lib/types'
import { type LiveBus, secondsSince } from './feed.ts'
import styles from './live.module.css'

const MPH = 3600 / 5280

/** Speed between the last two pings, when they are on one pattern and it went forward. */
function speedOf({ trail }: LiveBus): number | undefined {
  const [before, last] = trail.slice(-2)
  if (!before || !last || before[4] !== last[4] || last[3] < before[3]) return undefined
  return ((last[3] - before[3]) / ((last[2] - before[2]) / 1000)) * MPH
}

/** What serving has to work with for this bus right now, and what it doesn't have yet. */
export function LiveCard({ bus, now, pattern, onClose }: { bus: LiveBus; now: number; pattern: Pattern | undefined; onClose: () => void }) {
  const next = pattern?.points.find((point) => point.typ === 'S' && point.pdist > bus.pdist)
  const secondStop = pattern?.points.filter((point) => point.typ === 'S')[1]
  const known: [string, string][] = [
    ['Run', bus.stsd && bus.stst !== null ? `${formatDay(bus.stsd)}, starts ${formatServiceTime(bus.stst)}` : 'no run key'],
    ['Pattern', `${bus.pid}${pattern ? `, ${pattern.rtdir}` : ''}`],
    ['Along it', `${formatDistance(bus.pdist)}${pattern ? ` of ${formatDistance(pattern.ln)}` : ''}`],
    ['Next stop', next ? `${next.stpnm}, ${formatDistance(next.pdist - bus.pdist)} on` : pattern ? 'at its last stop' : 'pattern not exported'],
    ['Speed, last two pings', formatSpeed(speedOf(bus))],
    ['CTA says delayed', bus.dly ? 'yes' : 'no'],
    ['Pinged at', formatClock(bus.tmstmp, { withSeconds: true })],
    ['We had it', `${formatDuration(secondsSince(bus.inserted_at, bus.tmstmp))} later`],
  ]
  return (
    <section className={styles.card} aria-label="Chosen bus">
      <header>
        <div>
          <h2>
            Bus {bus.vid}, route {bus.rt}
          </h2>
          <p className="muted">to {bus.des}</p>
        </div>
        <button type="button" className="icon-btn" aria-label="Close" onClick={onClose}>
          <X size={16} aria-hidden />
        </button>
      </header>
      <h3>Known now</h3>
      <dl>
        {known.map(([name, value]) => (
          <div key={name}>
            <dt>{name}</dt>
            <dd>{value}</dd>
          </div>
        ))}
      </dl>
      <h3>Not known yet</h3>
      <ul>
        <li>Where it went in the {formatDuration(Math.floor(secondsSince(now, bus.tmstmp)))} since that ping</li>
        <li>When it leaves each stop ahead, which is the label</li>
        {secondStop && bus.pdist < secondStop.pdist && <li>Whether its trip has begun: it hasn’t passed its second stop</li>}
      </ul>
    </section>
  )
}
