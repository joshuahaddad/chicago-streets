import { Table2 } from 'lucide-react'
import { type ReactNode, useState } from 'react'

type Props = {
  title: string
  subtitle?: ReactNode
  legend?: ReactNode
  /** The same numbers as a `Table`. Gives the card a button that swaps the chart for it. */
  table?: ReactNode
  children: ReactNode
}

/** A titled box round a chart, with its legend and an optional table view. */
export function ChartCard({ title, subtitle, legend, table, children }: Props) {
  const [asTable, setAsTable] = useState(false)
  return (
    <section className="card" aria-label={title}>
      <header className="card-head">
        <div>
          <h2>{title}</h2>
          {subtitle && <p>{subtitle}</p>}
        </div>
        {table && (
          <button type="button" className="btn btn-quiet" aria-pressed={asTable} onClick={() => setAsTable(!asTable)}>
            <Table2 size={14} aria-hidden /> Table
          </button>
        )}
      </header>
      {legend && !asTable && <div className="card-legend">{legend}</div>}
      <div className="card-body">{asTable ? table : children}</div>
    </section>
  )
}
