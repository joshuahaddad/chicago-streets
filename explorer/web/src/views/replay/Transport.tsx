import { Pause, Play } from 'lucide-react'
import { formatNumber } from '@/lib/format'
import { formatServiceTime } from '@/lib/time'
import { Segmented } from '@/ui/controls'
import { clock, useClock } from './clock.ts'
import type { Timeline as Counts } from './data.ts'
import { countsAt } from './Timeline.tsx'
import styles from './replay.module.css'

const SPEEDS = [10, 60, 180, 600].map((n) => ({ value: String(n), label: `${n}×` }))

function Now({ counts }: { counts: Counts }) {
  const { s } = useClock()
  const { reporting, quiet } = countsAt(counts, s)
  return (
    <div className={styles.now}>
      <output className={styles.clock} aria-label="Time on the map">
        {formatServiceTime(s, { withSeconds: true })}
      </output>
      <span className="muted num">
        {formatNumber(reporting)} reporting{quiet > 0 && `, ${formatNumber(quiet)} quiet`}
      </span>
    </div>
  )
}

export function togglePlay(domain: readonly [number, number]) {
  const { playing, s } = clock.get()
  clock.set(playing ? { playing: false } : { playing: true, s: s >= domain[1] ? domain[0] : s })
}

export function Transport({ counts, domain, speed, onSpeed }: { counts: Counts; domain: readonly [number, number]; speed: number; onSpeed: (speed: number) => void }) {
  return (
    <div className={styles.transport}>
      <PlayButton domain={domain} />
      <Now counts={counts} />
      <Segmented label="Speed" options={SPEEDS} value={String(speed)} onChange={(next) => onSpeed(Number(next))} />
    </div>
  )
}

function PlayButton({ domain }: { domain: readonly [number, number] }) {
  const { playing } = useClock()
  const Icon = playing ? Pause : Play
  return (
    <button type="button" className={styles.play} aria-label={playing ? 'Pause' : 'Play'} title="Space" onClick={() => togglePlay(domain)}>
      <Icon size={18} fill="currentColor" strokeWidth={1.5} aria-hidden />
    </button>
  )
}
