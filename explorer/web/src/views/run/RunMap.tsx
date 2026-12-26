import type { Layer, PickingInfo } from '@deck.gl/core'
import { PathLayer, ScatterplotLayer } from '@deck.gl/layers'
import { memo, useMemo } from 'react'
import { ink, rgba, verdictStyle } from '@/lib/tokens'
import type { PatternPoint } from '@/lib/types'
import { type Camera, MapView } from '@/map/MapView'
import { markLayers, patternLayers } from '@/map/layers'
import { LabelCard, PingCard } from '@/ui/DataCard'
import { Legend } from '@/ui/Legend'
import type { Pointed } from './RunChart'
import { FAR_OFF_FT, type Model, type Ping, type Stop, boundsOfRun, busAt, factsOf, placeOn } from './model'

type Props = {
  model: Model
  camera: Camera | undefined
  onCamera: (camera: Camera) => void
  pings: (Ping | undefined)[]
  stops: (Stop | undefined)[]
  t: number | undefined
  onPoint: (pointed: Pointed | undefined) => void
  onPin: (pin: { ping?: Ping | undefined; stop?: Stop | undefined }) => void
}

type Place = [number, number]
type Ring = { at: Place; radius: number }

/** The run's pings on its patterns, with a line from each far-off ping to where its distance says it was. */
export const RunMap = memo(function RunMap({ model, camera, onCamera, pings, stops, t, onPoint, onPin }: Props) {
  const fit = useMemo(() => boundsOfRun(model), [model])
  const still = useMemo<Layer[]>(() => {
    const stopOf = (stretch: number, point: PatternPoint) =>
      model.stops.find((s) => s.stretch === stretch && s.stpid === point.stpid && s.seq === point.seq)
    const far = model.pings.flatMap((ping) => {
      if (ping.place_error_ft === null || ping.place_error_ft < FAR_OFF_FT) return []
      const said = placeOn(model.stretches[ping.stretch]!.points, ping.pdist)
      return said ? [{ ping, path: [[ping.lon, ping.lat], [said.lon, said.lat]] as Place[] }] : []
    })
    const [halos, marks] = markLayers<Ping>({
      id: 'pings',
      data: [...model.kept, ...model.pings.filter((p) => p.verdict !== 'kept')],
      position: (p) => [p.lon, p.lat],
      color: (p) => verdictStyle[p.verdict].color,
      shape: (p) => verdictStyle[p.verdict].shape,
      size: 8,
      onClick: (ping) => onPin({ ping }),
    })
    const hoverable = marks!.clone({
      onHover: ({ object }: PickingInfo<Ping>) => onPoint(object ? { t: model.sec(object.tmstmp), ping: object } : undefined),
    } as object)
    return [
      ...model.stretches.flatMap((stretch, i) =>
        stretch.points.length === 0
          ? []
          : patternLayers({
              pattern: { ...stretch, version: stretch.version ?? 0, versions: [], rtdir: stretch.rtdir ?? '', ln: stretch.ln ?? 0 },
              id: `stretch-${i}`,
              width: 3,
              onStop: (point) => onPin({ stop: stopOf(i, point) }),
            }).map((layer) =>
              layer.id.endsWith('-stops')
                ? layer.clone({
                    onHover: ({ object }: PickingInfo<PatternPoint>) => {
                      const stop = object && stopOf(i, object)
                      onPoint(stop && { t: stop.departed_at === null ? Number.NaN : model.sec(stop.departed_at), stop })
                    },
                  } as object)
                : layer,
            ),
      ),
      new PathLayer<(typeof far)[number]>({
        id: 'far',
        data: far,
        getPath: (d) => d.path,
        getColor: (d) => rgba(verdictStyle[d.ping.verdict].color, 130),
        getWidth: 1.5,
        widthUnits: 'pixels',
      }),
      halos!,
      hoverable,
    ]
  }, [model, onPin, onPoint])

  const [pinnedPing, pointedPing] = pings
  const [pinnedStop, pointedStop] = stops
  const layers = useMemo<Layer[]>(() => {
    const rings: Ring[] = [pinnedPing, pointedPing, pinnedStop, pointedStop].flatMap((thing) =>
      thing && thing.lat !== null && thing.lon !== null ? [{ at: [thing.lon, thing.lat], radius: 'verdict' in thing ? 9 : 7 }] : [],
    )
    const bus = t === undefined ? undefined : busAt(model, t)
    return [
      ...still,
      new ScatterplotLayer<Ring>({
        id: 'rings',
        data: rings,
        getPosition: (d) => d.at,
        getRadius: (d) => d.radius,
        radiusUnits: 'pixels',
        lineWidthUnits: 'pixels',
        filled: false,
        stroked: true,
        getLineColor: rgba(ink.selected),
        getLineWidth: 2.5,
      }),
      new ScatterplotLayer<{ lat: number; lon: number }>({
        id: 'bus',
        data: bus ? [bus] : [],
        getPosition: (d) => [d.lon, d.lat],
        getRadius: 7,
        radiusUnits: 'pixels',
        lineWidthUnits: 'pixels',
        getFillColor: rgba(ink.selected),
        getLineColor: [255, 255, 255, 255],
        getLineWidth: 2,
        stroked: true,
      }),
    ]
  }, [still, model, t, pinnedPing, pointedPing, pinnedStop, pointedStop])

  return (
    <MapView
      layers={layers}
      fit={fit}
      camera={camera}
      onCamera={onCamera}
      tooltip={({ layer, object }) => {
        if (!object) return null
        if (layer?.id === 'pings') return <PingCard ping={factsOf(model, object as Ping)} />
        const [, i] = layer?.id.match(/^stretch-(\d+)-stops$/) ?? []
        if (i === undefined) return null
        const point = object as PatternPoint
        return <LabelCard stop={point.stpnm!} label={model.stops.find((s) => s.stretch === Number(i) && s.seq === point.seq)} />
      }}
    >
      <Legend
        items={[
          { label: 'Where the labels put the bus', color: ink.selected, shape: 'circle' },
          { label: 'Its nearest ping', color: ink.selected, shape: 'ring' },
        ]}
      />
    </MapView>
  )
})
