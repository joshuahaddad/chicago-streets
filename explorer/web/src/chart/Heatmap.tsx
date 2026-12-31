import { type KeyboardEvent, type PointerEvent, type ReactNode, useRef, useState } from 'react'
import { useSize } from '@/lib/dom'
import { clamp } from '@/lib/scale'
import { ink } from '@/lib/tokens'
import { Tooltip } from '@/ui/Tooltip'

type Cell = { row: number; column: number }

type Props = {
  label: string
  rows: string[]
  columns: string[]
  /** Null or undefined leaves the cell blank. */
  value: (row: number, column: number) => number | null | undefined
  color: (value: number) => string
  /** The share of a cell's side to fill, 1 by default. A smaller square says fewer things are behind the value. */
  weight?: (row: number, column: number) => number
  tooltip: (cell: Cell, value: number | null | undefined) => ReactNode
  onCell?: (cell: Cell) => void
  selected?: Cell | undefined
  rowHeight?: number
  /** Cells grow to fill the width, and never go under this. */
  minCell?: number
  labelWidth?: number
}

const HEAD = 24
const GAP = 1

/** A grid of coloured cells. Hover, tap or arrow keys read a cell; click or Enter opens it. */
export function Heatmap(props: Props) {
  const { label, rows, columns, value, color, weight, tooltip, onCell, selected, rowHeight = 20, minCell = 18, labelWidth = 72 } = props
  const scroller = useRef<HTMLDivElement>(null)
  const { width } = useSize(scroller)
  const [active, setActive] = useState<(Cell & { x: number; y: number }) | null>(null)

  const cell = Math.max(minCell, (width - labelWidth - 1) / Math.max(1, columns.length))
  const bodyWidth = cell * columns.length
  const every = Math.max(1, Math.ceil(34 / cell))

  const at = (event: PointerEvent<SVGSVGElement>): Cell | null => {
    const box = event.currentTarget.getBoundingClientRect()
    const column = Math.floor((event.clientX - box.left) / cell)
    const row = Math.floor((event.clientY - box.top) / rowHeight)
    return column >= 0 && column < columns.length && row >= 0 && row < rows.length ? { row, column } : null
  }

  const onKeyDown = (event: KeyboardEvent) => {
    if (event.key === 'Enter' && active) {
      onCell?.(active)
      return
    }
    const [dr, dc] = { ArrowDown: [1, 0], ArrowUp: [-1, 0], ArrowRight: [0, 1], ArrowLeft: [0, -1] }[event.key] ?? []
    if (dr === undefined || dc === undefined) return
    event.preventDefault()
    const row = active ? clamp(active.row + dr, 0, rows.length - 1) : 0
    const column = active ? clamp(active.column + dc, 0, columns.length - 1) : 0
    const box = scroller.current
    if (!box) return
    const y = HEAD + row * rowHeight
    if (y - HEAD < box.scrollTop) box.scrollTop = y - HEAD
    else if (y + rowHeight > box.scrollTop + box.clientHeight) box.scrollTop = y + rowHeight - box.clientHeight
    const frame = box.getBoundingClientRect()
    setActive({ row, column, x: frame.left + labelWidth + (column + 0.5) * cell - box.scrollLeft, y: frame.top + y - box.scrollTop })
  }

  const outline = (target: Cell, stroke: string) => (
    <rect
      x={target.column * cell + 0.5}
      y={target.row * rowHeight + 0.5}
      width={cell - GAP}
      height={rowHeight - GAP}
      fill="none"
      stroke={stroke}
      strokeWidth={2}
    />
  )

  return (
    <div
      ref={scroller}
      className="heatmap"
      role="application"
      aria-label={`${label}. Arrow keys move between cells.`}
      tabIndex={0}
      onKeyDown={onKeyDown}
      onBlur={() => setActive(null)}
    >
      <div className="heatmap-head" style={{ width: labelWidth + bodyWidth, height: HEAD, paddingLeft: labelWidth }}>
        {columns.map((name, i) => (
          <span key={name} style={{ width: cell }}>
            {i % every === 0 ? name : ''}
          </span>
        ))}
      </div>
      <div className="heatmap-main" style={{ width: labelWidth + bodyWidth }}>
        <div className="heatmap-rows" style={{ width: labelWidth }}>
          {rows.map((name) => (
            <span key={name} style={{ height: rowHeight, lineHeight: `${rowHeight}px` }} title={name}>
              {name}
            </span>
          ))}
        </div>
        <svg
          width={bodyWidth}
          height={rows.length * rowHeight}
          data-clickable={onCell ? true : undefined}
          onPointerMove={(event) => {
            const hit = at(event)
            setActive(hit && { ...hit, x: event.clientX, y: event.clientY })
          }}
          onPointerLeave={() => setActive(null)}
          onClick={(event) => {
            const hit = at(event as unknown as PointerEvent<SVGSVGElement>)
            setActive(hit && { ...hit, x: event.clientX, y: event.clientY })
            if (hit) onCell?.(hit)
          }}
        >
          {rows.map((rowName, row) =>
            columns.map((columnName, column) => {
              const v = value(row, column)
              const missing = v === null || v === undefined || Number.isNaN(v)
              const share = missing || !weight ? 1 : weight(row, column)
              return (
                <rect
                  key={`${rowName}/${columnName}`}
                  x={column * cell + ((1 - share) * (cell - GAP)) / 2}
                  y={row * rowHeight + ((1 - share) * (rowHeight - GAP)) / 2}
                  width={share * (cell - GAP)}
                  height={share * (rowHeight - GAP)}
                  fill={missing ? '#f6f8fa' : color(v)}
                />
              )
            }),
          )}
          {selected && outline(selected, ink.selected)}
          {active && outline(active, ink.text)}
        </svg>
      </div>
      {active && (
        <Tooltip x={active.x} y={active.y}>
          {tooltip(active, value(active.row, active.column))}
        </Tooltip>
      )}
    </div>
  )
}
