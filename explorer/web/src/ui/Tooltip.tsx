import { type ReactNode, type RefObject, useLayoutEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'

const GAP = 14

type Props = {
  x: number
  y: number
  /** What `x` and `y` are measured from. The window when left out. */
  within?: RefObject<HTMLElement | null>
  children: ReactNode
}

/** A card beside a point, turned to stay on screen. Never the only place a value is shown. */
export function Tooltip({ x, y, within, children }: Props) {
  const ref = useRef<HTMLDivElement>(null)
  const [place, setPlace] = useState({ left: 0, top: 0 })
  useLayoutEffect(() => {
    const card = ref.current
    if (!card) return
    const origin = within?.current?.getBoundingClientRect() ?? { left: 0, top: 0 }
    const atX = origin.left + x
    const atY = origin.top + y
    const { width, height } = card.getBoundingClientRect()
    const left = Math.max(8, atX + GAP + width > window.innerWidth - 8 ? atX - GAP - width : atX + GAP)
    const top = Math.max(8, atY + GAP + height > window.innerHeight - 8 ? atY - GAP - height : atY + GAP)
    setPlace((last) => (last.left === left && last.top === top ? last : { left, top }))
  }, [x, y, within, children])
  return createPortal(
    <div ref={ref} className="tooltip" role="tooltip" style={place}>
      {children}
    </div>,
    document.body,
  )
}

export type Row = { label: string; value: ReactNode; color?: string }

/** The body most tooltips want: a title, then values with their names after them. */
export function TooltipRows({ title, rows }: { title?: ReactNode; rows: Row[] }) {
  return (
    <>
      {title && <div className="tooltip-title">{title}</div>}
      <table className="tooltip-rows">
        <tbody>
          {rows.map(({ label, value, color }) => (
            <tr key={label}>
              <td className="tooltip-value">{value}</td>
              <th scope="row">
                {color && <span className="line-key" style={{ background: color }} />}
                {label}
              </th>
            </tr>
          ))}
        </tbody>
      </table>
    </>
  )
}
