import type { Shape } from '@/lib/tokens'

/** Shapes drawn as an outline. The rest are filled. */
export const isOutline = (shape: Shape) => shape === 'ring' || shape === 'cross'

/** Adds a shape of radius `r` around a point to a path. Shared by charts, legends and map icons. */
export function shapePath(path: Path2D | CanvasRenderingContext2D, shape: Shape, x: number, y: number, r: number): void {
  switch (shape) {
    case 'circle':
      path.moveTo(x + r, y)
      path.arc(x, y, r, 0, Math.PI * 2)
      return
    case 'ring': {
      const inner = r * 0.8
      path.moveTo(x + inner, y)
      path.arc(x, y, inner, 0, Math.PI * 2)
      return
    }
    case 'square': {
      const half = r * 0.88
      path.rect(x - half, y - half, half * 2, half * 2)
      return
    }
    case 'diamond':
      path.moveTo(x, y - r * 1.2)
      path.lineTo(x + r * 1.2, y)
      path.lineTo(x, y + r * 1.2)
      path.lineTo(x - r * 1.2, y)
      path.closePath()
      return
    case 'triangle':
    case 'triangle-down': {
      const up = shape === 'triangle' ? 1 : -1
      path.moveTo(x, y - up * r * 1.15)
      path.lineTo(x + r * 1.1, y + up * r * 0.85)
      path.lineTo(x - r * 1.1, y + up * r * 0.85)
      path.closePath()
      return
    }
    case 'cross': {
      const arm = r * 0.8
      path.moveTo(x - arm, y - arm)
      path.lineTo(x + arm, y + arm)
      path.moveTo(x + arm, y - arm)
      path.lineTo(x - arm, y + arm)
    }
  }
}

/** The same shapes as SVG path data, on a 16 by 16 box. */
export const shapeSvg: Record<Shape, string> = {
  circle: 'M13 8a5 5 0 1 1-10 0 5 5 0 0 1 10 0Z',
  ring: 'M12.2 8a4.2 4.2 0 1 1-8.4 0 4.2 4.2 0 0 1 8.4 0Z',
  square: 'M3.6 3.6h8.8v8.8H3.6Z',
  diamond: 'M8 2l6 6-6 6-6-6Z',
  triangle: 'M8 2.4l5.4 9.8H2.6Z',
  'triangle-down': 'M8 13.6L2.6 3.8h10.8Z',
  cross: 'M4 4l8 8M12 4l-8 8',
}
