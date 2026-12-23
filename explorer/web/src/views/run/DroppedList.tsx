import { memo, useMemo } from 'react'
import { formatClock } from '@/lib/time'
import { verdictStyle } from '@/lib/tokens'
import { Mark } from '@/ui/Legend'
import { type Ping, droppedGroups } from './model'
import styles from './run.module.css'

const clock = (ping: Ping) => formatClock(ping.tmstmp, { withSeconds: true })

type Props = { pings: Ping[]; pinned: Ping | undefined; onPin: (ping: Ping) => void; onPoint: (ping: Ping | undefined) => void }

/** The pings that weren't kept, with the reason in words. Ones in a row with the same verdict are one entry. */
export const DroppedList = memo(function DroppedList({ pings, pinned, onPin, onPoint }: Props) {
  const groups = useMemo(() => droppedGroups(pings), [pings])
  if (groups.length === 0) return <p className={styles.none}>Every ping was kept.</p>
  return (
    <ul className={styles.dropped} onPointerLeave={() => onPoint(undefined)}>
      {groups.map(({ verdict, pings: group }) => {
        const [first, last] = [group[0]!, group.at(-1)!]
        const shown = group.find((p) => p === pinned) ?? first
        return (
          <li key={first.tmstmp}>
            <button type="button" aria-pressed={group.includes(pinned!)} onClick={() => onPin(shown)} onPointerEnter={() => onPoint(shown)}>
              <span className={styles.droppedHead}>
                <Mark {...verdictStyle[verdict]} />
                <strong>{verdictStyle[verdict].label}</strong>
                <span className="num">{group.length > 1 ? `${clock(first)} to ${clock(last)}` : clock(first)}</span>
                {group.length > 1 && <span className="muted">{group.length} pings</span>}
              </span>
              <span>
                {group.length > 1 && shown === first && 'The first: '}
                {shown.why}
              </span>
            </button>
          </li>
        )
      })}
    </ul>
  )
})
