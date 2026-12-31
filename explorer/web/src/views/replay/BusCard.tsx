import { LocateFixed, SkipBack } from 'lucide-react'
import { api } from '@/lib/api'
import { formatDelay, formatDistance, formatDuration, formatSpeed } from '@/lib/format'
import { formatServiceTime } from '@/lib/time'
import { verdictStyle } from '@/lib/tokens'
import type { RunId } from '@/lib/types'
import { useApi } from '@/lib/useApi'
import { Mark } from '@/ui/Legend'
import { clock } from './clock.ts'
import type { Bus } from './frame.ts'
import { OFF_LINE_COLOR } from './layers.ts'
import { OFF_LINE_FT } from './motion.ts'
import type { Run } from './useReplay.ts'
import styles from './replay.module.css'

/** Pings that say one place for this long are a layover, or a reading that froze. */
const STILL_S = 300

type Props = {
  id: RunId
  run: Run
  /** The bus on this run now, when it is on the map. */
  bus: Bus | undefined
  /** The run the same vehicle is on now, when it isn't this one. */
  other: Bus | undefined
  following: boolean
  onFollow: (on: boolean) => void
  onOther: (bus: Bus) => void
}

/** The chosen bus at this moment. The details panel has the whole run. */
export function BusCard({ id, run, bus, other, following, onFollow, onOther }: Props) {
  const details = useApi(api.runDetails(id))
  const verdict = bus && verdictStyle[bus.verdict]
  const length = details.data?.pids.length === 1 && bus ? run.lines.pdist[run.lines.pdist.length - 1] : undefined
  return (
    <section className={styles.bus} aria-label="Chosen bus">
      <header>
        <strong>
          Bus {id.vid}
          {details.data && `, route ${details.data.rt}`}
        </strong>
        {details.data?.des && <span className="muted">to {details.data.des}</span>}
      </header>
      {bus ? (
        <dl>
          <dt>Last ping</dt>
          <dd>{bus.quiet ? <b>silent for {formatDuration(bus.age)}</b> : `${Math.floor(bus.age)} s ago`}</dd>
          {bus.same >= STILL_S && (
            <>
              <dt>Same place for</dt>
              <dd>
                <b>{formatDuration(Math.floor(bus.same / 60) * 60)}</b>
              </dd>
            </>
          )}
          <dt>Speed</dt>
          <dd>{formatSpeed(bus.speed)}</dd>
          <dt>At its last stop</dt>
          <dd>{formatDelay(bus.delay)}</dd>
          <dt>Along its pattern</dt>
          <dd>
            {formatDistance(bus.pdist)}
            {length !== undefined && ` of ${formatDistance(length)}`}
          </dd>
          <dt>From its line</dt>
          <dd>
            {bus.placeError > OFF_LINE_FT && <span className="line-key" style={{ background: OFF_LINE_COLOR }} />} {formatDistance(bus.placeError)}
          </dd>
          <dt>Verdict</dt>
          <dd className="fact-mark" title={verdict!.meaning}>
            <Mark {...verdict!} /> {verdict!.label}
          </dd>
        </dl>
      ) : (
        <p>
          Not on this run now. Its pings go from {formatServiceTime(run.from)} to {formatServiceTime(run.to)}.
        </p>
      )}
      <footer>
        <button type="button" className="btn" aria-pressed={following} onClick={() => onFollow(!following)}>
          <LocateFixed size={14} aria-hidden /> Follow
        </button>
        <button type="button" className="btn" onClick={() => clock.set({ s: run.from })}>
          <SkipBack size={14} aria-hidden /> Run’s start
        </button>
        {other && (
          <button type="button" className="btn" onClick={() => onOther(other)}>
            Now on route {other.rt}, {formatServiceTime(other.stst)}
          </button>
        )}
      </footer>
    </section>
  )
}
