import type { Layer, PickingInfo } from '@deck.gl/core'
import { IconLayer, PathLayer, ScatterplotLayer } from '@deck.gl/layers'
import { isOutline, shapePath } from '@/chart/shapes'
import { type Shape, ink, rgba } from '@/lib/tokens'
import type { Pattern, PatternPoint } from '@/lib/types'

type Place = [number, number]

const CELL = 64
const SHAPES = ['circle', 'square', 'diamond', 'triangle', 'triangle-down', 'ring', 'cross'] as const
type Icon = Shape | `${Shape}-halo` | 'heading'
const ICONS: Icon[] = [...SHAPES, ...SHAPES.map((s) => `${s}-halo` as const), 'heading']
const iconMapping = Object.fromEntries(
  ICONS.map((name, i) => [name, { x: i * CELL, y: 0, width: CELL, height: CELL, mask: true }]),
)

let atlas: string | undefined
function iconAtlas(): string {
  if (atlas) return atlas
  const canvas = document.createElement('canvas')
  canvas.width = CELL * ICONS.length
  canvas.height = CELL
  const ctx = canvas.getContext('2d')!
  ctx.lineJoin = 'round'
  ctx.lineCap = 'round'
  const radius = CELL * 0.29
  const shapeAt = (shape: Shape, i: number) => {
    ctx.beginPath()
    shapePath(ctx, shape, (i + 0.5) * CELL, CELL / 2, radius)
  }
  for (const [i, shape] of SHAPES.entries()) {
    shapeAt(shape, i)
    ctx.lineWidth = 9
    if (isOutline(shape)) ctx.stroke()
    else ctx.fill()

    shapeAt(shape, SHAPES.length + i)
    ctx.lineWidth = isOutline(shape) ? 21 : 13
    ctx.stroke()
    if (!isOutline(shape)) ctx.fill()
  }
  const x = (ICONS.length - 0.5) * CELL
  ctx.beginPath()
  ctx.moveTo(x, CELL * 0.3)
  ctx.lineTo(x + CELL * 0.16, CELL * 0.66)
  ctx.lineTo(x, CELL * 0.57)
  ctx.lineTo(x - CELL * 0.16, CELL * 0.66)
  ctx.closePath()
  ctx.fill()
  atlas = canvas.toDataURL()
  return atlas
}

/** An icon's drawn shape fills this share of its cell. */
const FILL = 0.58

type MarkOptions<T> = {
  id: string
  data: readonly T[]
  position: (d: T) => Place
  color: (d: T) => string
  shape?: (d: T) => Shape
  /** Across, in px. */
  size?: number
  dim?: (d: T) => boolean
  onClick?: (d: T) => void
  /**
   * Whatever `position`, `color`, `shape` and `dim` read besides `d`, such as the colour mode.
   * deck.gl only asks them again when `data` or this changes.
   */
  depends?: unknown
}

const clicker = <T>(onClick: ((d: T) => void) | undefined) =>
  onClick
    ? {
        onClick: ({ object }: PickingInfo<T>) => {
          if (object) onClick(object)
          return true
        },
      }
    : {}

/** Pings, or any dots, each with a white halo. Give `verdictOf(d.verdict).shape` as the shape. */
export function markLayers<T>(options: MarkOptions<T>): Layer[] {
  const { id, data, position, color, shape = () => 'circle', size = 9, dim = () => false, onClick, depends } = options
  const triggers = { getPosition: depends, getIcon: depends, getColor: depends }
  const common = { data, iconAtlas: iconAtlas(), iconMapping, getPosition: position, updateTriggers: triggers }
  return [
    new IconLayer<T>({
      ...common,
      id: `${id}-halo`,
      getIcon: (d) => `${shape(d)}-halo`,
      getSize: size / FILL,
      getColor: (d) => [255, 255, 255, dim(d) ? 60 : 235],
    }),
    new IconLayer<T>({
      ...common,
      id,
      getIcon: shape,
      getSize: size / FILL,
      getColor: (d) => rgba(color(d), dim(d) ? 60 : 255),
      pickable: true,
      ...clicker(onClick),
    }),
  ]
}

type BusOptions<T> = Omit<MarkOptions<T>, 'shape'> & {
  /** Degrees clockwise from north, as in `hdg`. */
  heading: (d: T) => number
  selected?: (d: T) => boolean
}

/** Buses as discs with an arrow for the way they face. A selected one is bigger, with a dark ring. */
export function busLayers<T>(options: BusOptions<T>): Layer[] {
  const { id, data, position, heading, color, size = 18, selected = () => false, dim = () => false, onClick, depends } = options
  const triggers = { getPosition: depends, getFillColor: depends, getLineColor: depends, getRadius: depends, getAngle: depends, getColor: depends }
  return [
    new ScatterplotLayer<T>({
      id,
      data,
      getPosition: position,
      radiusUnits: 'pixels',
      lineWidthUnits: 'pixels',
      getRadius: (d) => (selected(d) ? size * 0.68 : size / 2),
      getFillColor: (d) => rgba(color(d), dim(d) ? 60 : 255),
      getLineColor: (d) => (selected(d) ? rgba(ink.selected) : [255, 255, 255, dim(d) ? 80 : 255]),
      getLineWidth: 2,
      stroked: true,
      pickable: true,
      updateTriggers: triggers,
      ...clicker(onClick),
    }),
    new IconLayer<T>({
      id: `${id}-heading`,
      data,
      iconAtlas: iconAtlas(),
      iconMapping,
      getIcon: () => 'heading',
      getPosition: position,
      getAngle: (d) => -heading(d),
      getSize: size * 1.25,
      getColor: (d) => [255, 255, 255, dim(d) ? 120 : 255],
      updateTriggers: triggers,
    }),
  ]
}

type PatternOptions = {
  pattern: Pattern
  /** Prefix for the layers' ids, when a map draws several patterns. */
  id?: string
  color?: string
  width?: number
  stops?: boolean
  selectedStop?: string | undefined
  onStop?: (stop: PatternPoint) => void
}

/** A pattern's line, with its stops as small rings. */
export function patternLayers(options: PatternOptions): Layer[] {
  const { pattern, id = `pattern-${pattern.pid}`, color = ink.pattern, width = 4, stops = true, selectedStop, onStop } = options
  const path = pattern.points.map(({ lon, lat }): Place => [lon, lat])
  const line = { data: [path], getPath: (d: Place[]) => d, widthUnits: 'pixels', capRounded: true, jointRounded: true } as const
  const layers: Layer[] = [
    new PathLayer<Place[]>({ ...line, id: `${id}-casing`, getColor: [255, 255, 255, 230], getWidth: width + 3 }),
    new PathLayer<Place[]>({ ...line, id: `${id}-line`, getColor: rgba(color, 170), getWidth: width }),
  ]
  if (stops) {
    const isSelected = (d: PatternPoint) => d.stpid === selectedStop
    layers.push(
      new ScatterplotLayer<PatternPoint>({
        id: `${id}-stops`,
        data: pattern.points.filter((d) => d.typ === 'S'),
        getPosition: (d) => [d.lon, d.lat],
        radiusUnits: 'pixels',
        lineWidthUnits: 'pixels',
        getRadius: (d) => (isSelected(d) ? 7 : 3.5),
        getFillColor: [255, 255, 255, 255],
        getLineColor: (d) => rgba(isSelected(d) ? ink.selected : color),
        getLineWidth: (d) => (isSelected(d) ? 3 : 1.5),
        stroked: true,
        pickable: true,
        updateTriggers: { getRadius: selectedStop, getLineColor: selectedStop, getLineWidth: selectedStop },
        ...clicker(onStop),
      }),
    )
  }
  return layers
}
