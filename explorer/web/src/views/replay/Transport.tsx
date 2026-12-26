import { Pause, Play } from 'lucide-react'
import { formatNumber } from '@/lib/format'
import { formatServiceTime } from '@/lib/time'
import { Segmented } from '@/ui/controls'
import { clock, useClock, usePlaying } from './clock.ts'
import type { Chunk, Timeline as Counts } from './data.ts'
import { countBuses } from './frame.ts'
import { countsAt } from './Timeline.tsx'
import styles from './replay.module.css'

const SPEEDS = [10, 60, 180, 600].map((n) => ({ value: String(n), label: `${n}×` }))

type NowProps = {
  /** The pings on the map, counted exactly. Until they load, the timeline's nearest count stands in. */
  chunk: Chunk | undefined
  counts: Counts
}

function Now({ chunk, counts }: NowProps) {
  const { s } = useClock()
  const { reporting, quiet } = chunk ? countBuses(chunk, s) : countsAt(counts, s)
  return (
    <div className={styles.now}>
      <output className={styles.clock} aria-label="Time on the map">
        {formatServiceTime(s, { withSeconds: true })}
      </output>
      <span className="muted num">
        {formatNumber(reporting)} reporting{quiet > 0 && `, ${formatNumber(quiet)} silent`}
      </span>
    </div>
  )
}

export function togglePlay(domain: readonly [number, number]) {
  const { playing, s } = clock.get()
  clock.set(playing ? { playing: false } : { playing: true, s: s >= domain[1] ? domain[0] : s })
}

export function Transport({ chunk, counts, domain, speed, onSpeed }: NowProps & { domain: readonly [number, number]; speed: number; onSpeed: (speed: number) => void }) {
  return (
    <div className={styles.transport}>
      <PlayButton domain={domain} />
      <Now chunk={chunk} counts={counts} />
      <Segmented label="Speed" options={SPEEDS} value={String(speed)} onChange={(next) => onSpeed(Number(next))} />
    </div>
  )
}

function PlayButton({ domain }: { domain: readonly [number, number] }) {
  const playing = usePlaying()
  const Icon = playing ? Pause : Play
  return (
    <button type="button" className={styles.play} aria-label={playing ? 'Pause' : 'Play'} title="Space" onClick={() => togglePlay(domain)}>
      <Icon size={18} fill="currentColor" strokeWidth={1.5} aria-hidden />
    </button>
  )
}
