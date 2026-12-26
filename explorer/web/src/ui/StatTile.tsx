import type { ReactNode } from 'react'

type Props = {
  label: string
  value: ReactNode
  /** What the number is out of, or against. */
  note?: ReactNode
  /** Marks a number that needs a look. Say why in `note`: colour alone isn't enough. */
  tone?: 'bad'
}

export function StatTile({ label, value, note, tone }: Props) {
  return (
    <div className="stat" data-tone={tone}>
      <div className="stat-label">{label}</div>
      <div className="stat-value">{value}</div>
      {note && <div className="stat-note">{note}</div>}
    </div>
  )
}

export const StatRow = ({ children }: { children: ReactNode }) => <div className="stat-row">{children}</div>
