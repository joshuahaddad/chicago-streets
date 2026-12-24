import 'maplibre-gl/dist/maplibre-gl.css'
import type { Layer, PickingInfo } from '@deck.gl/core'
import { MapboxOverlay } from '@deck.gl/mapbox'
import { type MapLibreEvent, Map as MapLibreMap, MercatorCoordinate, NavigationControl, type StyleSpecification, setWorkerUrl } from 'maplibre-gl'
import workerUrl from 'maplibre-gl/dist/maplibre-gl-worker.mjs?worker&url'
import { type ReactNode, useEffect, useRef, useState } from 'react'
import { Tooltip } from '@/ui/Tooltip'

setWorkerUrl(workerUrl)

const BASEMAP: string = import.meta.env.VITE_EXPLORER_BASEMAP_URL || 'https://tiles.openfreemap.org/styles/positron'
const PLAIN: StyleSpecification = {
  version: 8,
  sources: {},
  layers: [{ id: 'background', type: 'background', paint: { 'background-color': '#f2f3f0' } }],
}
const PADDING = 32
const STYLE_WAIT_MS = 6000
const CHICAGO: Camera = [-87.68, 41.86, 10]

/** Longitude, latitude and zoom. `p.camera()` keeps one in the URL. */
export type Camera = readonly [number, number, number]
/** West, south, east, north. */
export type Bounds = readonly [number, number, number, number]

/** The box round some places, for `fit`. Memoise it: a new value moves the map. */
export function boundsOf(places: Iterable<{ lon: number; lat: number }>): Bounds | undefined {
  let [west, south, east, north] = [Infinity, Infinity, -Infinity, -Infinity]
  for (const { lon, lat } of places) {
    west = Math.min(west, lon)
    east = Math.max(east, lon)
    south = Math.min(south, lat)
    north = Math.max(north, lat)
  }
  return west <= east ? [west, south, east, north] : undefined
}

type Props = {
  /** deck.gl layers, bottom first. Memoise them. */
  layers: Layer[]
  /** Where to look, from the URL. Wins over `fit` when the map opens. */
  camera?: Camera | undefined
  /** After the map moves. Write it to the URL with `{ replace: true }`. */
  onCamera?: (camera: Camera) => void
  /** Shows this box when there is no camera, and again whenever the box changes. */
  fit?: Bounds | undefined
  /** What to say about the thing under the pointer. Null says nothing. */
  tooltip?: (info: PickingInfo) => ReactNode
  /** Drawn over the map's upper left corner, for a legend. `fit` keeps clear of it. */
  children?: ReactNode
}

const same = (a: readonly number[] | undefined, b: readonly number[] | undefined) =>
  a === b || (a !== undefined && b !== undefined && a.every((v, i) => Math.abs(v - b[i]!) < 1e-5))

const cameraOf = (map: MapLibreMap): Camera => {
  const { lng, lat } = map.getCenter()
  return [lng, lat, map.getZoom()]
}

/** Room round a box so that the legend covers none of it: centred if that is clear, else below the legend or beside it. */
function clearOf(legend: HTMLElement | null, map: MapLibreMap, [west, south, east, north]: Bounds) {
  const even = { top: PADDING, bottom: PADDING, left: PADDING, right: PADDING }
  if (!legend) return even
  const { clientWidth, clientHeight } = map.getContainer()
  const [legendRight, legendBottom] = [legend.offsetLeft + legend.offsetWidth, legend.offsetTop + legend.offsetHeight]
  const zoom = (padding: typeof even) => map.cameraForBounds([west, south, east, north], { padding })?.zoom ?? 0
  const [a, b] = [MercatorCoordinate.fromLngLat([west, north]), MercatorCoordinate.fromLngLat([east, south])]
  const px = 512 * 2 ** zoom(even)
  if ((clientWidth - (b.x - a.x) * px) / 2 > legendRight || (clientHeight - (b.y - a.y) * px) / 2 > legendBottom) return even
  const below = { ...even, top: Math.min(legendBottom + PADDING / 2, clientHeight * 0.4) }
  const beside = { ...even, left: legendRight + PADDING / 2 }
  return clientWidth - beside.left > 2 * PADDING && zoom(beside) > zoom(below) ? beside : below
}

/** The basemap with deck.gl layers over it. It fills its parent. */
export function MapView({ layers, camera, onCamera, fit, tooltip, children }: Props) {
  const container = useRef<HTMLDivElement>(null)
  const legend = useRef<HTMLDivElement>(null)
  const [map, setMap] = useState<MapLibreMap>()
  const [failed, setFailed] = useState<'basemap' | 'map'>()
  const [hover, setHover] = useState<PickingInfo | null>(null)
  const overlay = useRef<MapboxOverlay>(undefined)
  const latest = useRef({ camera, onCamera, fit })
  const applied = useRef<{ camera?: Camera | undefined; fit?: Bounds | undefined }>({})

  useEffect(() => {
    latest.current = { camera, onCamera, fit }
  })

  useEffect(() => {
    const start = latest.current
    const [lon, lat, zoom] = start.camera ?? CHICAGO
    let created: MapLibreMap
    try {
      created = new MapLibreMap({
        container: container.current!,
        style: BASEMAP,
        center: [lon, lat],
        zoom,
        maxPitch: 0,
        dragRotate: false,
        attributionControl: { compact: true },
      })
    } catch {
      // oxlint-disable-next-line react/set-state-in-effect -- only trying to draw says whether WebGL is there
      setFailed('map')
      return
    }
    created.touchZoomRotate.disableRotation()
    created.addControl(new NavigationControl({ showCompass: false }), 'top-right')
    const deck = new MapboxOverlay({ interleaved: false, layers: [], pickingRadius: 8, onHover: (info) => setHover(info.picked ? info : null) })
    created.addControl(deck)
    const goPlain = () => {
      if (created.isStyleLoaded()) return
      setFailed('basemap')
      created.setStyle(PLAIN)
    }
    created.on('error', goPlain)
    // Until it has a style the map doesn't move, so one that never answers would leave the view where it began.
    const waiting = setTimeout(goPlain, STYLE_WAIT_MS)
    created.once('style.load', () => clearTimeout(waiting))
    created.on('moveend', (event: MapLibreEvent) => {
      const { camera: known, onCamera: report } = latest.current
      const now = cameraOf(created)
      if ((event.originalEvent || known) && !same(now, known)) report?.(now)
    })
    created.on('movestart', () => setHover(null))
    overlay.current = deck
    applied.current = { camera: start.camera }
    setMap(created)
    return () => {
      clearTimeout(waiting)
      overlay.current = undefined
      created.remove()
      setMap(undefined)
    }
  }, [])

  useEffect(() => {
    overlay.current?.setProps({ layers })
  }, [layers, map])

  useEffect(() => {
    if (!map) return
    const before = applied.current
    applied.current = { camera, fit }
    if (camera && !same(camera, before.camera) && !same(camera, cameraOf(map))) {
      map.jumpTo({ center: [camera[0], camera[1]], zoom: camera[2] })
    } else if (fit && !same(fit, before.fit) && (before.fit || !camera)) {
      map.fitBounds([fit[0], fit[1], fit[2], fit[3]], {
        padding: clearOf(legend.current, map, fit),
        maxZoom: 15,
        animate: before.fit !== undefined,
      })
    } else {
      applied.current.fit = fit ?? before.fit
    }
  }, [map, camera, fit])

  const content = hover && tooltip?.(hover)
  return (
    <div className="map">
      <div ref={container} className="map-canvas" data-clickable={hover ? true : undefined} />
      {children && (
        <div ref={legend} className="map-legend">
          {children}
        </div>
      )}
      {failed && (
        <div className="map-notice" role="status">
          {failed === 'map' ? 'This browser can’t draw the map: it needs WebGL 2.' : 'The basemap didn’t load. The data is still drawn.'}
        </div>
      )}
      {hover && content && (
        <Tooltip x={hover.x} y={hover.y} within={container}>
          {content}
        </Tooltip>
      )}
    </div>
  )
}
