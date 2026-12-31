import type { Layer } from '@deck.gl/core'
import { PathLayer, ScatterplotLayer } from '@deck.gl/layers'
import { bracketColor, rgba } from '@/lib/tokens'
import { busLayers } from '@/map/layers'
import { type LiveBus, secondsSince } from './feed.ts'

const QUIET_AFTER_S = 120

/** A trail in pieces, broken where the bus was quiet. */
function piecesOf(bus: LiveBus): [number, number][][] {
  const pieces: [number, number][][] = [[]]
  for (const [i, [lon, lat, at]] of bus.trail.entries()) {
    const before = bus.trail[i - 1]
    if (before && at - before[2] > QUIET_AFTER_S * 1000) pieces.push([])
    pieces.at(-1)!.push([lon, lat])
  }
  return pieces.filter((piece) => piece.length > 1)
}

/** Buses where they were last heard, coloured by how long ago that was. A quiet one is a ring. */
export function liveLayers(buses: LiveBus[], now: number, onBus: (bus: LiveBus) => void): Layer[] {
  const age = (d: LiveBus) => secondsSince(now, d.tmstmp)
  const small = buses.length > 220
  const heard = buses.filter((d) => age(d) <= QUIET_AFTER_S)
  const quiet = buses.filter((d) => age(d) > QUIET_AFTER_S)
  const trails = buses.flatMap((bus) => piecesOf(bus).map((path) => ({ path, bus })))
  return [
    new PathLayer<(typeof trails)[number]>({
      id: 'trails',
      data: trails,
      getPath: (d) => d.path,
      getColor: (d) => rgba(bracketColor(age(d.bus)), 110),
      getWidth: small ? 2 : 4,
      widthUnits: 'pixels',
      capRounded: true,
      jointRounded: true,
    }),
    new ScatterplotLayer<LiveBus>({
      id: 'quiet',
      data: quiet,
      getPosition: (d) => [d.lon, d.lat],
      getRadius: small ? 4.5 : 7,
      radiusUnits: 'pixels',
      lineWidthUnits: 'pixels',
      getLineWidth: 2,
      stroked: true,
      getFillColor: [255, 255, 255, 160],
      getLineColor: (d) => rgba(bracketColor(age(d))),
      pickable: true,
      onClick: ({ object }) => {
        if (object) onBus(object)
        return true
      },
    }),
    ...busLayers<LiveBus>({
      id: 'heard',
      data: heard,
      position: (d) => [d.lon, d.lat],
      heading: (d) => d.hdg,
      color: (d) => bracketColor(age(d)),
      size: small ? 11 : 17,
      onClick: onBus,
    }),
  ]
}
