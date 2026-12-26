import { type KeyboardEvent, type PointerEvent, type ReactNode, useCallback, useEffect, useId, useMemo, useRef, useState } from 'react'
import { useCoarsePointer, useSize } from '@/lib/dom'
import { clamp } from '@/lib/scale'
import { ink } from '@/lib/tokens'
import { Tooltip } from '@/ui/Tooltip'
import styles from './health.module.css'

export type Place = { row: string; column: string | null }
export type Fill = { color: string; size: number } | 'nothing-heard' | null

type Props = {
  label: string
  rows: string[]
  columns: string[]
  rowLabel: (row: string) => ReactNode
  columnLabel: (column: string, index: number) => string
  /** A column drawn after a rule: the first hour past midnight. */
  ruleBefore?: string | undefined
  /** Adds a last column, whose `column` is null, for the whole row. */
  whole: string | undefined
  fill: (place: Place) => Fill
  tooltip: (place: Place) => ReactNode
  onPick: (place: Place) => void
  selected: Place | undefined
}

const HEAD = 22
const LABEL = 86
const WHOLE_GAP = 8
// Room on the right for the last column's outline and its name.
const EDGE = 6

const samePlace = (a: Place, b: Place) => a.row === b.row && a.column === b.column

/** Coloured squares whose size says how much is behind them, with a hatch where something should have been heard. */
export function Grid(props: Props) {
  const { label, rows, columns, rowLabel, columnLabel, ruleBefore, whole, fill, tooltip, onPick, selected } = props
  const scroller = useRef<HTMLDivElement>(null)
  const { width } = useSize(scroller)
  const rowHeight = useCoarsePointer() ? 26 : 20
  const hatch = useId()
  const [active, setActive] = useState<(Place & { x: number; y: number }) | null>(null)

  const places = useMemo(() => (whole ? [...columns, null] : columns), [columns, whole])
  const cell = Math.max(14, Math.floor(((width - LABEL - EDGE - (whole ? WHOLE_GAP : 0)) / Math.max(1, places.length)) * 100) / 100)
  const left = useCallback((index: number) => index * cell + (places[index] === null ? WHOLE_GAP : 0), [cell, places])
  const bodyWidth = places.length * cell + (whole ? WHOLE_GAP : 0)
  const every = Math.max(1, Math.ceil(26 / cell))

  const chosenRow = selected ? rows.indexOf(selected.row) : -1
  useEffect(() => {
    const box = scroller.current
    if (!box || chosenRow < 0) return
    const top = chosenRow * rowHeight
    if (top < box.scrollTop || top + rowHeight + HEAD > box.scrollTop + box.clientHeight) box.scrollTop = top - box.clientHeight / 2
  }, [chosenRow, rowHeight, rows])

  const body = useMemo(
    () =>
      rows.flatMap((row, r) =>
        places.map((column, c) => {
          const shown = fill({ row, column })
          if (!shown) return null
          const heard = shown !== 'nothing-heard'
          const w = heard ? (cell - 1) * shown.size : cell - 1
          const h = heard ? (rowHeight - 1) * shown.size : rowHeight - 1
          return (
            <rect
              key={`${row}/${column}`}
              x={left(c) + (cell - 1 - w) / 2}
              y={r * rowHeight + (rowHeight - 1 - h) / 2}
              width={w}
              height={h}
              fill={heard ? shown.color : `url(#${hatch})`}
            />
          )
        }),
      ),
    [rows, places, fill, cell, left, rowHeight, hatch],
  )

  const at = (event: { currentTarget: SVGSVGElement; clientX: number; clientY: number }): Place | null => {
    const box = event.currentTarget.getBoundingClientRect()
    const x = event.clientX - box.left
    const inBody = x < columns.length * cell
    const column = inBody ? Math.floor(x / cell) : x >= left(columns.length) ? columns.length : -1
    const row = rows[Math.floor((event.clientY - box.top) / rowHeight)]
    return row !== undefined && column in places ? { row, column: places[column]! } : null
  }

  const onKeyDown = (event: KeyboardEvent) => {
    const step = { ArrowRight: [0, 1], ArrowLeft: [0, -1], ArrowDown: [1, 0], ArrowUp: [-1, 0] }[event.key]
    const from = active ?? selected
    if (event.key === 'Enter' && active) onPick(active)
    if (!step || rows.length === 0) return
    event.preventDefault()
    const row = clamp((from ? rows.indexOf(from.row) : -step[0]!) + step[0]!, 0, rows.length - 1)
    const column = clamp((from ? places.indexOf(from.column) : -step[1]!) + step[1]!, 0, places.length - 1)
    const box = scroller.current!
    const y = row * rowHeight
    if (y < box.scrollTop) box.scrollTop = y
    else if (y + rowHeight + HEAD > box.scrollTop + box.clientHeight) box.scrollTop = y + rowHeight + HEAD - box.clientHeight
    const frame = box.getBoundingClientRect()
    setActive({ row: rows[row]!, column: places[column]!, x: frame.left + LABEL + left(column) + cell / 2, y: frame.top + HEAD + y - box.scrollTop })
  }

  const outline = (place: Place, color: string) => {
    const row = rows.indexOf(place.row)
    const column = places.indexOf(place.column)
    if (row < 0 || column < 0) return null
    return <rect x={left(column) - 1} y={row * rowHeight - 1} width={cell + 1} height={rowHeight + 1} fill="none" stroke={color} strokeWidth={2} />
  }
  const rule = ruleBefore === undefined ? -1 : columns.indexOf(ruleBefore)

  return (
    <div
      ref={scroller}
      className={styles.grid}
      role="application"
      aria-label={`${label}. Arrow keys move between cells, Enter picks one.`}
      tabIndex={0}
      onKeyDown={onKeyDown}
      onBlur={() => setActive(null)}
    >
      <div className={styles.gridHead} style={{ width: LABEL + bodyWidth + EDGE, height: HEAD, paddingLeft: LABEL }}>
        {columns.map((column, i) => (
          <span key={column} style={{ width: cell }}>
            {i % every === 0 ? columnLabel(column, i) : ''}
          </span>
        ))}
        {whole && <span style={{ width: cell, marginLeft: WHOLE_GAP }}>{whole}</span>}
      </div>
      <div className={styles.gridBody} style={{ width: LABEL + bodyWidth + EDGE }}>
        <div className={styles.gridRows} style={{ width: LABEL }}>
          {rows.map((row) => (
            <span key={row} style={{ height: rowHeight, lineHeight: `${rowHeight}px` }} data-on={row === selected?.row || undefined}>
              {rowLabel(row)}
            </span>
          ))}
        </div>
        <svg
          width={bodyWidth}
          height={rows.length * rowHeight}
          onPointerMove={(event: PointerEvent<SVGSVGElement>) => {
            const place = at(event)
            setActive(place && { ...place, x: event.clientX, y: event.clientY })
          }}
          onPointerLeave={() => setActive(null)}
          onClick={(event) => {
            const place = at(event)
            if (place) onPick(place)
          }}
        >
          <defs>
            <pattern id={hatch} width={5} height={5} patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
              <rect width={5} height={5} fill="#f6f8fa" />
              <line x1={0} y1={0} x2={0} y2={5} stroke={ink.axis} strokeWidth={2} />
            </pattern>
          </defs>
          {body}
          {rule > 0 && <line x1={left(rule) - 0.5} x2={left(rule) - 0.5} y1={0} y2={rows.length * rowHeight} stroke={ink.muted} strokeDasharray="2 3" />}
          {selected && outline(selected, ink.selected)}
          {active && !(selected && samePlace(active, selected)) && outline(active, ink.muted)}
        </svg>
      </div>
      {active && (
        <Tooltip x={active.x} y={active.y}>
          {tooltip(active)}
        </Tooltip>
      )}
    </div>
  )
}
