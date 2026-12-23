import { type KeyboardEvent, type ReactNode, useMemo, useRef, useState } from 'react'
import { useCoarsePointer, useSize } from '@/lib/dom'
import { clamp } from '@/lib/scale'

export type Column<T> = {
  key: string
  header: string
  /** A CSS grid track: `90px`, or `minmax(120px, 1fr)`. */
  width?: string
  align?: 'right'
  render: (row: T) => ReactNode
  /** What to sort by. Leave it out for a column that can't be sorted. Missing values go last. */
  sort?: (row: T) => number | string | null | undefined
}

export type Sort = { key: string; desc: boolean }

type Props<T> = {
  label: string
  rows: T[]
  columns: Column<T>[]
  rowKey: (row: T) => string
  onRow?: (row: T) => void
  selected?: string | undefined
  sort?: Sort
  /** Pass this with `sort` to keep the order in the URL. */
  onSort?: (sort: Sort) => void
}

const OVERSCAN = 8

function compare(a: number | string | null | undefined, b: number | string | null | undefined, desc: boolean): number {
  const noA = a === null || a === undefined || Number.isNaN(a)
  const noB = b === null || b === undefined || Number.isNaN(b)
  if (noA || noB) return Number(noA) - Number(noB)
  const order =
    typeof a === 'number' && typeof b === 'number' ? a - b : String(a).localeCompare(String(b), 'en', { numeric: true })
  return desc ? -order : order
}

/** A table that only draws the rows in sight, so 100,000 rows are fine. It fills its parent's height. */
export function Table<T>({ label, rows, columns, rowKey, onRow, selected, sort: given, onSort }: Props<T>) {
  const scroller = useRef<HTMLDivElement>(null)
  const { height } = useSize(scroller)
  const rowHeight = useCoarsePointer() ? 44 : 32
  const [top, setTop] = useState(0)
  const [active, setActive] = useState(0)
  const [ownSort, setOwnSort] = useState<Sort | undefined>(given)
  const sort = onSort ? given : ownSort

  const sorted = useMemo(() => {
    const by = columns.find((c) => c.key === sort?.key)?.sort
    return by && sort ? rows.toSorted((a, b) => compare(by(a), by(b), sort.desc)) : rows
  }, [rows, columns, sort])

  const first = Math.max(0, Math.floor(top / rowHeight) - OVERSCAN)
  const last = Math.min(sorted.length, Math.ceil((top + height) / rowHeight) + OVERSCAN)
  const gridTemplateColumns = columns.map((c) => c.width ?? 'minmax(80px, 1fr)').join(' ')

  const sortBy = (column: Column<T>) => {
    const next = { key: column.key, desc: sort?.key === column.key ? !sort.desc : column.align === 'right' }
    if (onSort) onSort(next)
    else setOwnSort(next)
  }

  const onKeyDown = (event: KeyboardEvent) => {
    if (event.target !== event.currentTarget) return
    const page = Math.max(1, Math.floor(height / rowHeight) - 2)
    const to = {
      ArrowDown: active + 1,
      ArrowUp: active - 1,
      PageDown: active + page,
      PageUp: active - page,
      Home: 0,
      End: sorted.length - 1,
    }[event.key]
    if (to !== undefined) {
      event.preventDefault()
      const next = clamp(to, 0, Math.max(0, sorted.length - 1))
      setActive(next)
      const box = scroller.current
      if (!box) return
      if (next * rowHeight < box.scrollTop) box.scrollTop = next * rowHeight
      else if ((next + 2) * rowHeight > box.scrollTop + box.clientHeight) box.scrollTop = (next + 2) * rowHeight - box.clientHeight
    } else if (event.key === 'Enter' && onRow && sorted[active] !== undefined) {
      event.preventDefault()
      onRow(sorted[active])
    }
  }

  return (
    <div
      ref={scroller}
      className="table"
      role="grid"
      aria-label={label}
      aria-rowcount={sorted.length + 1}
      tabIndex={0}
      onScroll={(event) => setTop(event.currentTarget.scrollTop)}
      onKeyDown={onKeyDown}
    >
      <div className="table-inner">
        <div className="table-head" role="row" style={{ gridTemplateColumns }}>
          {columns.map((column) => {
            const on = sort?.key === column.key
            return (
              <div
                key={column.key}
                role="columnheader"
                data-align={column.align}
                aria-sort={on ? (sort.desc ? 'descending' : 'ascending') : undefined}
              >
                {column.sort ? (
                  <button type="button" onClick={() => sortBy(column)}>
                    {column.header}
                    <span aria-hidden className={on ? undefined : 'is-hidden'}>
                      {on && sort.desc ? '↓' : '↑'}
                    </span>
                  </button>
                ) : (
                  column.header
                )}
              </div>
            )
          })}
        </div>
        <div role="presentation" style={{ height: sorted.length * rowHeight, position: 'relative' }}>
          {sorted.slice(first, last).map((row, i) => {
            const index = first + i
            const key = rowKey(row)
            return (
              <div
                key={key}
                role="row"
                aria-rowindex={index + 2}
                aria-selected={key === selected}
                className="table-row"
                data-active={index === active || undefined}
                data-clickable={onRow ? true : undefined}
                style={{ gridTemplateColumns, height: rowHeight, transform: `translateY(${index * rowHeight}px)` }}
                onClick={() => {
                  setActive(index)
                  onRow?.(row)
                }}
              >
                {columns.map((column) => (
                  <div key={column.key} role="gridcell" data-align={column.align}>
                    {column.render(row)}
                  </div>
                ))}
              </div>
            )
          })}
        </div>
      </div>
    </div>
  )
}
