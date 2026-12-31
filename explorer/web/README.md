# Explorer web app

The shell every view sits in. You own `src/views/<view>/` and edit nothing else. `/kit` shows every shared piece with made-up data: copy from `src/views/kit/index.tsx`.

```sh
npm ci
npm run dev:mock                                        # with a made-up API, no database needed
EXPLORER_API_URL=http://127.0.0.1:8000 npm run dev      # against the real one
npm run check                                           # types, lint, unit tests, build
npm run smoke -- --shots <folder>                       # after a build: every view, two screen sizes
```

The unit tests and the smoke test are in `tests/`.

## A view

`meta.ts` holds its label, icon, and `scope`: the pickers the context bar shows. `index.tsx` exports the component, which returns a `<View>`. Put the view's own CSS in a `*.module.css` beside it.

```tsx
<View toolbar={<Segmented label="Colour by" options={OPTIONS} value={color} onChange={(c) => set({ color: c })} />}>
  <MapView layers={layers} fit={fit} />
</View>
```

`layout="fill"` (the default) gives the content the exact height left. `layout="scroll"` is for a page of cards.

## State

All of it goes in the URL. The day, route, pattern and selection are shared, and survive a change of view. The rest is yours.

```tsx
const params = defineParams({ t: p.num(), color: p.oneOf(['speed', 'verdict'], 'speed'), cam: p.camera() })

const [{ t, color }, set] = useUrlState(params)
set({ color: 'verdict' })              // the back button undoes it
set({ t: 25_830 }, { replace: true })  // scrubbing: many a second, no history

const day = useDay()                   // needs 'day' in scope
const { rt, pid } = useScope()         // setScope({ rt: '49' }) changes them
const run = useRunId()                 // the run in /run/:stsd/:vid/:stst
```

Only a change to the parameters you name renders you again, so give a playhead its own small component.

## Fetch

```tsx
const pattern = useApi(pid ? api.pattern(pid) : null)          // null waits
const pings = useApi(arrow('/api/replay/pings', { day, rt }))  // or json<Row[]>(…)

<Async result={pings} label="pings" isEmpty={(t) => t.numRows === 0} empty={<Empty title="No pings" />}>
  {(table) => <Chart table={table} />}
</Async>
```

Answers are cached for good, and a request nobody waits for is cancelled. Pass a third argument to `json` or `arrow`, in ms, for data that changes. While a new URL loads, `data` is still the last answer and `stale` is true: `{ keep: false }` turns that off. In event handlers use `fetchQuery(query, signal)`.

`numbers(table, 'tmstmp')` gives a `Float64Array` with NaN for null, `strings(table, 'vid')` an array, and `groups(vid, stst)` where each run starts and ends in a sorted table. The API must send Arrow uncompressed.

## Select

```tsx
select({ type: 'run', day, vid, stst })   // or { type: 'stop', stpid }, { type: 'pattern', pid }
const selection = useSelection()
<Link href={viewHref('replay', { day, rt, pid, sel: selection, params: { t: 25_830 } })}>Replay</Link>
```

That opens the details panel, with its flag button. Links into your view carry `day`, `rt`, `pid` and `sel`, so show whatever is selected. `<FlagButton target={{ type: 'ping', id }} />` flags anything else.

## Map

```tsx
const layers = useMemo(() => [
  ...patternLayers({ pattern, onStop: (s) => select({ type: 'stop', stpid: s.stpid! }) }),
  ...busLayers({ id: 'buses', data: buses, position: (b) => [b.lon, b.lat], heading: (b) => b.hdg,
    color: (b) => delayColor(b.delay_s), selected: (b) => b.id === chosen, depends: chosen, onClick: openRun }),
], [pattern, buses, chosen])

<MapView layers={layers} fit={useMemo(() => boundsOf(pattern.points), [pattern])} camera={cam}
  onCamera={(c) => set({ cam: c }, { replace: true })} tooltip={({ object }) => object?.des} />
```

`markLayers` draws pings, with a shape as well as a colour. Put whatever an accessor reads besides its row in `depends`, or deck.gl won't ask again. Any deck.gl layer works too.

## Chart

```tsx
const marks = useMemo<PlotMark[]>(() => runs.map((r) => ({ type: 'line', id: r.id, x: r.t, y: r.feet,
  color: (i) => speedColor(r.speed[i]) })), [runs])

<Plot label="Distance against time" marks={marks} cursor={t} tooltip={({ id, index }) => …}
  x={{ domain: [18_000, 90_000], kind: 'service-time' }} y={{ domain: [0, pattern.ln], kind: 'distance' }} />
```

`Plot` is our own canvas chart, not a library: a time-space view is hundreds of lines with their own times, coloured by segment, which uPlot's shared x column doesn't fit, and SVG is too slow for. Marks are `line`, `points`, `rule`, `band`, and `draw` for anything else. `gutter` fixes the width of the y labels so stacked charts line up, and `onHover` reports the pointer in data units. There are also `Heatmap`, `TimeSlider`, `Table`, `StatTile`, and `ChartCard`, whose `table` gives a chart its table view.

## Cards

`<PingCard ping={pingFacts(ping, lastKept)} />` and `<LabelCard stop={name} label={label} />`, from `@/ui/DataCard`, are how every view describes a ping or a label. Don't add fields or sentences to one.

## Time and colour

Chart in seconds of the service day, which pass 86,400 after midnight: `toServiceSeconds(day, epochMs)`, `fromServiceSeconds`, `formatServiceTime(95_640)` is `02:34 +1`. `formatClock` and `formatDateTime` take epoch ms. All of it is Chicago time.

Colours come from `src/lib/tokens.ts` and never from a hex in a view: `verdictStyle`, `speedColor`, `delayColor`, `bracketColor`, `heatColor`, `seriesColors`. Pass `speedSteps` and the like to `<Legend items>`.
