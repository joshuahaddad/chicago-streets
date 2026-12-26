import type { ReactNode } from 'react'

type Props = {
  /** The view's own controls, in one row above everything they scope. */
  toolbar?: ReactNode
  /** `fill` gives the content the exact height left (a map, one chart). `scroll` lets it run long. */
  layout?: 'fill' | 'scroll'
  children: ReactNode
}

/** The frame every view sits in. */
export function View({ toolbar, layout = 'fill', children }: Props) {
  return (
    <div className="view">
      {toolbar && <div className="toolbar">{toolbar}</div>}
      <div className={`view-body is-${layout}`}>{children}</div>
    </div>
  )
}
