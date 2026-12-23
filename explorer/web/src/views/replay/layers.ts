import type { Layer } from '@deck.gl/core'
import { IconLayer, LineLayer, PathLayer, ScatterplotLayer } from '@deck.gl/layers'
import { ink, rgba, seriesColors, verdictStyle } from '@/lib/tokens'
import { markLayers } from '@/map/layers'
import type { Chunk, LineSet, Stop } from './data.ts'
import type { Frame, Trails } from './frame.ts'
import { type Place, pingAt, placeOnLine } from './motion.ts'

export const OFF_LINE_COLOR = seriesColors[2]
/** How long a chosen bus's pings stay behind it. */
const PINGS_BACK_S = 600

let arrowAtlas: string | undefined
function arrow(): string {
  if (arrowAtlas) return arrowAtlas
  const canvas = document.createElement('canvas')
  canvas.width = canvas.height = 64
  const ctx = canvas.getContext('2d')!
  ctx.moveTo(32, 12)
  ctx.lineTo(46, 48)
  ctx.lineTo(32, 39)
  ctx.lineTo(18, 48)
  ctx.fill()
  arrowAtlas = canvas.toDataURL()
  return arrowAtlas
}

/** The lines a bus can be on: faint for the whole city, plain for a chosen route or pattern. */
export function lineLayers(lines: LineSet, { faint, onStop, selectedStop }: { faint: boolean; onStop: (stop: Stop) => void; selectedStop?: string | undefined }): Layer[] {
  const path = { data: lines.paths, getPath: (d: LineSet['paths'][number]) => (faint ? d.rough : d.path), widthUnits: 'pixels', capRounded: true, jointRounded: true } as const
  if (faint) return [new PathLayer({ ...path, id: 'lines', getColor: rgba(ink.pattern, 34), getWidth: 1 })]
  return [
    new PathLayer({ ...path, id: 'lines-casing', getColor: [255, 255, 255, 230], getWidth: 6 }),
    new PathLayer({ ...path, id: 'lines', getColor: rgba(ink.pattern, 90), getWidth: 3 }),
    new ScatterplotLayer<Stop>({
      id: 'stops',
      data: lines.stops,
      getPosition: (d) => [d.lon, d.lat],
      getRadius: 18,
      radiusMaxPixels: 5,
      getLineWidth: 7,
      lineWidthMaxPixels: 1.5,
      stroked: true,
      getFillColor: [255, 255, 255, 255],
      getLineColor: rgba(ink.pattern),
      pickable: true,
      onClick: ({ object }) => {
        if (object) onStop(object)
        return true
      },
    }),
    ringLayer(
      'chosen-stop',
      lines.stops.filter((d) => d.stpid === selectedStop),
    ),
  ]
}

/** Every bus at one moment, with trails, and a tie to the line for one that is far off it. */
export function frameLayers(frame: Frame, { few, verdicts, onBus }: { few: boolean; verdicts: boolean; onBus: (bus: number) => void }): Layer[] {
  const size = few ? { radiusMinPixels: 6, radiusMaxPixels: 10 } : { radiusMinPixels: 3.2, radiusMaxPixels: 9 }
  return [
    trailLayer('trails', frame.trails, few),
    trailLayer('trail-heads', frame.heads, few),
    ...offLineLayers('off-line', frame.tethers),
    new ScatterplotLayer({
      id: 'buses',
      data: {
        length: frame.buses,
        attributes: {
          getPosition: { value: frame.place, size: 2 },
          getFillColor: { value: frame.fill, size: 4 },
          getLineColor: { value: frame.line, size: 4 },
          getRadius: { value: frame.radius, size: 1 },
        },
      },
      radiusScale: 60,
      ...size,
      stroked: true,
      lineWidthUnits: 'pixels',
      getLineWidth: few ? 1.5 : 1,
      pickable: true,
      onClick: ({ index }) => {
        if (index >= 0) onBus(index)
        return true
      },
    }),
    new IconLayer({
      id: 'headings',
      data: {
        length: frame.buses,
        attributes: {
          getPosition: { value: frame.place, size: 2 },
          getColor: { value: frame.arrow, size: 4 },
          getAngle: { value: frame.angle, size: 1 },
        },
      },
      iconAtlas: arrow(),
      iconMapping: { arrow: { x: 0, y: 0, width: 64, height: 64, mask: true } },
      getIcon: () => 'arrow',
      sizeUnits: 'meters',
      getSize: 120,
      sizeMinPixels: few ? 11 : 0,
      sizeMaxPixels: 20,
    }),
    ...(verdicts
      ? markLayers({
          id: 'set-aside',
          data: frame.setAside,
          position: (d) => [d.lon, d.lat],
          color: (d) => verdictStyle[d.verdict].color,
          shape: (d) => verdictStyle[d.verdict].shape,
          size: few ? 13 : 9,
        }).map((layer) => layer.clone({ pickable: false }))
      : []),
  ]
}

const trailLayer = (id: string, { pieces, from, to, color }: Trails, few: boolean): Layer =>
  new LineLayer({
    id,
    data: {
      length: pieces,
      attributes: {
        getSourcePosition: { value: from, size: 2 },
        getTargetPosition: { value: to, size: 2 },
        getColor: { value: color, size: 4 },
      },
    },
    getWidth: few ? 4 : 2,
    widthUnits: 'pixels',
  })

type Tether = Frame['tethers'][number]

const offLineLayers = (id: string, data: Tether[], color: string = OFF_LINE_COLOR): Layer[] => [
  new LineLayer<Tether>({
    id,
    data,
    getSourcePosition: (d) => d.from,
    getTargetPosition: (d) => d.to,
    getColor: rgba(color, 200),
    getWidth: 1.5,
    widthUnits: 'pixels',
  }),
  new ScatterplotLayer<Tether>({
    id: `${id}-ends`,
    data,
    getPosition: (d) => d.to,
    getRadius: 3.5,
    radiusUnits: 'pixels',
    lineWidthUnits: 'pixels',
    getLineWidth: 1.5,
    stroked: true,
    getFillColor: [255, 255, 255, 255],
    getLineColor: rgba(color),
  }),
]

/** A chosen run: its line, and its pings of the last ten minutes, each tied to where its pdist puts it. */
export function runLayers(run: Chunk, lines: LineSet, s: number): Layer[] {
  const { track } = run
  const now = run.buses > 0 ? pingAt(track, 0, s) : -1
  const recent: number[] = []
  for (let i = now; i >= 0 && s - track.s[i]! <= PINGS_BACK_S; i--) recent.push(i)
  const ties: Tether[] = []
  for (const i of recent) {
    const end = { lon: 0, lat: 0 }
    if (placeOnLine(lines, track.line[i]!, track.pdist[i]!, end)) {
      ties.push({ from: [track.lon[i]!, track.lat[i]!], to: [end.lon, end.lat] })
    }
  }
  return [
    ...offLineLayers('run-ties', ties),
    ...markLayers<number>({
      id: 'run-pings',
      data: recent,
      position: (i) => [track.lon[i]!, track.lat[i]!],
      color: (i) => styleOf(run, i).color,
      shape: (i) => styleOf(run, i).shape,
      size: 8,
    }),
  ]
}

export function runLineLayer(run: Chunk, lines: LineSet): Layer {
  const on = new Set(run.track.line)
  return new PathLayer({
    id: 'run-line',
    data: lines.paths.filter((d) => on.has(d.line)),
    getPath: (d) => d.path,
    getColor: rgba(ink.selected, 150),
    getWidth: 3,
    widthUnits: 'pixels',
    capRounded: true,
    jointRounded: true,
  })
}

const styleOf = (run: Chunk, i: number) => verdictStyle[run.verdict.values[run.verdict.code[i]!] as keyof typeof verdictStyle]

/** A dark ring round whatever is chosen. */
export const ringLayer = (id: string, places: Place[]): Layer =>
  new ScatterplotLayer<Place>({
    id,
    data: places,
    getPosition: (d) => [d.lon, d.lat],
    getRadius: 12,
    radiusUnits: 'pixels',
    lineWidthUnits: 'pixels',
    getLineWidth: 3,
    stroked: true,
    filled: false,
    getLineColor: rgba(ink.selected),
  })
