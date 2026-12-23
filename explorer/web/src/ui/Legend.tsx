import { isOutline, shapeSvg } from '@/chart/shapes'
import { formatNumber } from '@/lib/format'
import { type Shape, VERDICTS, type Verdict, verdictStyle } from '@/lib/tokens'

type Key = Shape | 'line' | 'dashes'

export function Mark({ color, shape = 'square', size = 12 }: { color: string; shape?: Key; size?: number }) {
  if (shape === 'line') return <span className="line-key" style={{ background: color }} aria-hidden />
  if (shape === 'dashes') {
    return <span className="line-key" style={{ background: `linear-gradient(90deg, ${color} 6px, transparent 6px 9px, ${color} 9px)` }} aria-hidden />
  }
  const outline = isOutline(shape)
  return (
    <svg width={size} height={size} viewBox="0 0 16 16" aria-hidden className="mark">
      <path d={shapeSvg[shape]} fill={outline ? 'none' : color} stroke={outline ? color : 'none'} strokeWidth={2.4} />
    </svg>
  )
}

export type LegendItem = { label: string; color: string; shape?: Key; count?: number; title?: string }

type LegendProps = {
  title?: string
  items: LegendItem[]
  /** Labels switched off. With `onToggle`, each item is a button. */
  off?: string[]
  onToggle?: (label: string) => void
}

/** What the colours mean. Pass `speedSteps`, `delaySteps` or `bracketSteps` straight in as `items`. */
export function Legend({ title, items, off = [], onToggle }: LegendProps) {
  return (
    <div className="legend">
      {title && <span className="legend-title">{title}</span>}
      <ul>
        {items.map((item) => {
          const body = (
            <>
              <Mark color={item.color} {...(item.shape ? { shape: item.shape } : {})} />
              <span>{item.label}</span>
              {item.count !== undefined && <span className="legend-count">{formatNumber(item.count)}</span>}
            </>
          )
          return (
            <li key={item.label} title={item.title}>
              {onToggle ? (
                <button type="button" aria-pressed={!off.includes(item.label)} onClick={() => onToggle(item.label)}>
                  {body}
                </button>
              ) : (
                body
              )}
            </li>
          )
        })}
      </ul>
    </div>
  )
}

/** The verdicts with their shapes, and their counts when given. Verdicts that count zero are left out. */
export function VerdictLegend({
  counts,
  off,
  onToggle,
}: {
  counts?: Partial<Record<Verdict, number>>
  off?: Verdict[]
  onToggle?: (verdict: Verdict) => void
}) {
  const shown = VERDICTS.filter((v) => !counts || (counts[v] ?? 0) > 0)
  const byLabel = new Map(shown.map((v) => [verdictStyle[v].label, v]))
  return (
    <Legend
      title="Verdict"
      items={shown.map((v) => ({
        ...verdictStyle[v],
        title: verdictStyle[v].meaning,
        ...(counts ? { count: counts[v] ?? 0 } : {}),
      }))}
      {...(off ? { off: off.map((v) => verdictStyle[v].label) } : {})}
      {...(onToggle ? { onToggle: (label: string) => onToggle(byLabel.get(label)!) } : {})}
    />
  )
}
