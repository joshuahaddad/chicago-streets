import { useMemo } from 'react'
import { Heatmap } from '@/chart/Heatmap'
import { Plot, type PlotMark, type PlotView } from '@/chart/Plot'
import { TimeSlider } from '@/chart/TimeSlider'
import { formatDelay, formatDistance, formatNumber, formatPercent, formatSpeed } from '@/lib/format'
import { defineParams, p } from '@/lib/params'
import { type Reading, pingFacts } from '@/lib/ping'
import { ApiError } from '@/lib/query'
import { formatServiceTime } from '@/lib/time'
import { VERDICTS, bracketSteps, delayColor, delaySteps, heatColor, heatRamp, speedColor, speedSteps, verdictStyle } from '@/lib/tokens'
import { useUrlState } from '@/lib/useUrlState'
import { MapView, boundsOf } from '@/map/MapView'
import { busLayers, markLayers, patternLayers } from '@/map/layers'
import { Empty, ErrorState, Loading } from '@/ui/Async'
import { ChartCard } from '@/ui/Card'
import { Combobox } from '@/ui/Combobox'
import { LabelCard, PingCard } from '@/ui/DataCard'
import { Legend, Mark, VerdictLegend } from '@/ui/Legend'
import { StatRow, StatTile } from '@/ui/StatTile'
import { type Column, Table } from '@/ui/Table'
import { TooltipRows } from '@/ui/Tooltip'
import { View } from '@/ui/View'
import { Checkbox, Segmented } from '@/ui/controls'
import {
  type FakePing,
  type FakeRow,
  type FakeRun,
  fakeDomain,
  fakeHours,
  fakePattern,
  fakePings,
  fakeRoutes,
  fakeRows,
  fakeRuns,
  fakeShares,
  placeAt,
} from './fake'

const params = defineParams({
  t: p.num(25_800),
  color: p.oneOf(['verdict', 'speed'], 'verdict'),
  pings: p.bool(true),
  route: p.str(),
  stop: p.str(),
  cam: p.camera(),
  tx: p.range(),
  ty: p.range(),
})

const runById = new Map(fakeRuns.map((run) => [run.id, run]))
const fit = boundsOf(fakePattern.points)
const lastPing = fakePings.at(-1)!
const CARD_PING: Reading = { at: Date.parse('2026-01-07T14:00:00Z'), pid: 1, pdist: 1000, verdict: 'kept', speed_mph: null }

const runColumns: Column<FakeRun>[] = [
  { key: 'id', header: 'Run', render: (r) => r.id, sort: (r) => r.id },
  { key: 'start', header: 'Starts', align: 'right', render: (r) => formatServiceTime(r.t[0]!), sort: (r) => r.t[0] },
  { key: 'end', header: 'Reaches', align: 'right', render: (r) => formatDistance(r.feet.at(-1)), sort: (r) => r.feet.at(-1) },
]

const rowColumns: Column<FakeRow>[] = [
  { key: 'id', header: 'Run', width: '120px', render: (r) => r.id, sort: (r) => r.id },
  { key: 'route', header: 'Route', render: (r) => r.route, sort: (r) => r.route },
  { key: 'pings', header: 'Pings', align: 'right', width: '80px', render: (r) => formatNumber(r.pings), sort: (r) => r.pings },
  { key: 'delay', header: 'Delay', align: 'right', width: '110px', render: (r) => formatDelay(r.delay), sort: (r) => r.delay },
  {
    key: 'verdict',
    header: 'Verdict',
    width: '130px',
    render: (r) => (
      <span className="fact-mark">
        <Mark {...verdictStyle[r.verdict]} /> {verdictStyle[r.verdict].label}
      </span>
    ),
    sort: (r) => r.verdict,
  },
]

function MapDemo() {
  const [{ t, color, pings, cam, stop }, set] = useUrlState(params)
  const now = fakePings.findLast((ping) => ping.t <= t && ping.verdict === 'kept') ?? fakePings[0]!
  const layers = useMemo(() => {
    const buses = [
      { id: 'a', feet: now.pdist, delay: 40 },
      { id: 'b', feet: 14_000, delay: 640 },
      { id: 'c', feet: 6_000, delay: -200 },
    ]
    return [
      ...patternLayers({ pattern: fakePattern, selectedStop: stop, onStop: ({ stpid }) => set({ stop: stpid ?? undefined }) }),
      ...(pings
        ? markLayers<FakePing>({
            id: 'pings',
            data: fakePings,
            position: (d) => [d.lon, d.lat],
            color: (d) => (color === 'verdict' ? verdictStyle[d.verdict].color : speedColor(d.speed)),
            shape: (d) => verdictStyle[d.verdict].shape,
            depends: color,
          })
        : []),
      ...busLayers({
        id: 'buses',
        data: buses,
        position: (d) => placeAt(d.feet),
        heading: () => 90,
        color: (d) => delayColor(d.delay),
        selected: (d) => d.id === 'a',
      }),
    ]
  }, [now, color, pings, stop, set])
  return (
    <ChartCard
      title="Map"
      subtitle="MapView with patternLayers, markLayers and busLayers. The camera is in the URL."
      legend={color === 'verdict' ? <VerdictLegend /> : <Legend title="Speed" items={speedSteps} />}
    >
      <div className="toolbar kit-controls">
        <Segmented
          label="Colour pings by"
          value={color}
          options={[
            { value: 'verdict', label: 'Verdict' },
            { value: 'speed', label: 'Speed' },
          ]}
          onChange={(next) => set({ color: next })}
        />
        <Checkbox label="Pings" checked={pings} onChange={(on) => set({ pings: on })} />
        <span className="muted num">{formatServiceTime(t, { withSeconds: true })}</span>
      </div>
      <div style={{ height: 340, display: 'flex' }}>
        <MapView
          layers={layers}
          fit={fit}
          camera={cam}
          onCamera={(next) => set({ cam: next }, { replace: true })}
          tooltip={({ layer, object }) =>
            layer?.id === 'pings' ? (
              <TooltipRows
                title={formatServiceTime(object.t, { withSeconds: true })}
                rows={[
                  { label: 'verdict', value: verdictStyle[(object as FakePing).verdict].label },
                  { label: 'speed', value: formatSpeed(object.speed) },
                ]}
              />
            ) : layer?.id.endsWith('stops') ? (
              object.stpnm
            ) : null
          }
        >
          <Legend title="Delay" items={delaySteps} />
        </MapView>
      </div>
      <TimeSlider label="Time" domain={[25_200, lastPing.t]} value={t} onChange={(next) => set({ t: next }, { replace: true })} />
    </ChartCard>
  )
}

function RunPlot() {
  const [{ t }, set] = useUrlState(params)
  const marks = useMemo<PlotMark[]>(() => {
    const kept = fakePings.filter((ping) => ping.verdict === 'kept')
    return [
      { type: 'band', id: 'gap', axis: 'x', from: 26_300, to: 26_600, color: verdictStyle.stale.color, label: 'made-up gap' },
      { type: 'line', id: 'path', x: kept.map((d) => d.t), y: kept.map((d) => d.pdist), color: '#9dc8f7', hit: false },
      {
        type: 'points',
        id: 'pings',
        x: fakePings.map((d) => d.t),
        y: fakePings.map((d) => d.pdist),
        color: (i) => verdictStyle[fakePings[i]!.verdict].color,
        shape: (i) => verdictStyle[fakePings[i]!.verdict].shape,
        size: 9,
      },
      { type: 'rule', id: 'end', axis: 'y', at: 19_000, label: 'last stop, 3.60 mi' },
    ]
  }, [])
  return (
    <ChartCard
      title="Points, a band, a rule and a playhead"
      subtitle="Click to move the playhead. It moves without a redraw."
      legend={<VerdictLegend counts={Object.fromEntries(VERDICTS.map((v) => [v, fakePings.filter((d) => d.verdict === v).length]))} />}
    >
      <Plot
        label="Distance against time for one made-up run"
        height={420}
        x={{ domain: [25_200, lastPing.t + 60], kind: 'service-time' }}
        y={{ domain: [0, 20_000], label: 'Distance along the pattern', kind: 'distance' }}
        marks={marks}
        cursor={t}
        onClick={(_, at) => set({ t: Math.round(at.x) })}
        tooltip={({ index }) => {
          const ping = fakePings[index]!
          return (
            <TooltipRows
              title={formatServiceTime(ping.t, { withSeconds: true })}
              rows={[
                { label: 'verdict', value: verdictStyle[ping.verdict].label, color: verdictStyle[ping.verdict].color },
                { label: 'along the pattern', value: formatDistance(ping.pdist) },
                { label: 'speed', value: formatSpeed(ping.speed) },
              ]}
            />
          )
        }}
      />
    </ChartCard>
  )
}

function ManyLines() {
  const [{ tx, ty }, set] = useUrlState(params)
  const marks = useMemo<PlotMark[]>(
    () => fakeRuns.map((run) => ({ type: 'line', id: run.id, x: run.t, y: run.feet, color: (i) => speedColor(run.speed[i]), width: 1.5 })),
    [],
  )
  const view = useMemo<PlotView | undefined>(() => (tx && ty ? { x: tx, y: ty } : undefined), [tx, ty])
  return (
    <ChartCard
      title="50,000 points"
      subtitle="Lines coloured by segment, with stops as ticks. Drag pans, pinch or ctrl and wheel zooms, double-click resets."
      legend={<Legend title="Speed" items={speedSteps.map((s) => ({ ...s, shape: 'line' }))} />}
      table={
        <div style={{ height: 380, display: 'flex' }}>
          <Table label="Made-up runs" rows={fakeRuns} columns={runColumns} rowKey={(r) => r.id} />
        </div>
      }
    >
      <Plot
        label="Distance against time for 250 made-up runs"
        height={380}
        zoom="xy"
        x={{ domain: fakeDomain, kind: 'service-time' }}
        y={{
          domain: [0, fakePattern.ln],
          label: 'Stop',
          ticks: fakePattern.points.map((stop) => ({ value: stop.pdist, label: stop.stpnm! })),
        }}
        marks={marks}
        view={view}
        onView={(next) => set({ tx: next?.x, ty: next?.y }, { replace: true })}
        tooltip={({ id, index, x, y }) => (
          <TooltipRows
            title={id}
            rows={[
              { label: 'clock', value: formatServiceTime(x) },
              { label: 'along the pattern', value: formatDistance(y) },
              { label: 'speed', value: formatSpeed(runById.get(id)!.speed[index]) },
            ]}
          />
        )}
      />
    </ChartCard>
  )
}

const heatItems = heatRamp
  .filter((_, i) => i % 2 === 1)
  .map((color, i) => ({ color, label: `${i * 25}–${(i + 1) * 25}%` }))

export default function Kit() {
  const [{ route }, set] = useUrlState(params)
  const rows = useMemo(() => (route ? fakeRows.filter((r) => r.route === route) : fakeRows), [route])
  return (
    <View
      layout="scroll"
      toolbar={
        <>
          <Combobox
            label="Route"
            placeholder="All routes"
            clearable
            value={route}
            options={fakeRoutes.map((value) => ({ value, label: value }))}
            onChange={(next) => set({ route: next })}
          />
          <span className="muted">Every shared piece, with made-up data. Copy from src/views/kit/index.tsx.</span>
        </>
      }
    >
      <StatRow>
        <StatTile label="Runs" value="18,809" note="made up" />
        <StatTile label="Stops labelled" value="94.2%" note="of 1.1M expected" />
        <StatTile label="Bracket over 120 s" value="3.1%" note="twice the day before" tone="bad" />
        <StatTile label="Median delay" value={formatDelay(95)} />
      </StatRow>
      <div className="grid-2">
        <MapDemo />
        <RunPlot />
      </div>
      <ManyLines />
      <div className="grid-2">
        <ChartCard title="Heatmap" subtitle="Click a cell to filter the table by its route." legend={<Legend title="Share" items={heatItems} />}>
          <div style={{ height: 380 }}>
            <Heatmap
              label="Made-up share of long brackets by route and hour"
              rows={fakeRoutes}
              columns={fakeHours}
              value={(r, c) => fakeShares[r]![c]}
              color={heatColor}
              labelWidth={56}
              onCell={({ row }) => set({ route: fakeRoutes[row] })}
              tooltip={(cell, value) => (
                <TooltipRows
                  title={`${fakeRoutes[cell.row]}, ${fakeHours[cell.column]}`}
                  rows={[{ label: 'share', value: value === null ? 'no runs' : formatPercent(value) }]}
                />
              )}
            />
          </div>
        </ChartCard>
        <ChartCard title="Table" subtitle={`${formatNumber(rows.length)} rows, drawn as they scroll into sight`}>
          <div style={{ height: 410, display: 'flex' }}>
            <Table label="Made-up runs" rows={rows} columns={rowColumns} rowKey={(r) => r.id} />
          </div>
        </ChartCard>
      </div>
      <ChartCard title="Cards" subtitle="A ping and a label, the same fields every time">
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 40, fontSize: 12 }}>
          <PingCard ping={pingFacts({ ...CARD_PING, at: CARD_PING.at + 30_000, pdist: 2600, verdict: 'too_fast' }, CARD_PING)} />
          <PingCard ping={pingFacts(CARD_PING, undefined)} />
          <LabelCard stop="Made-up stop 1" label={{ scheduled_at: CARD_PING.at, departed_at: CARD_PING.at + 300_000, delay_s: 300, bracket_s: 30, withdrawn: false }} />
          <LabelCard stop="Made-up stop 2" label={undefined} />
        </div>
      </ChartCard>
      <div className="grid-2">
        <ChartCard title="Colours" subtitle="From src/lib/tokens.ts">
          <div style={{ display: 'grid', gap: 10 }}>
            <VerdictLegend />
            <Legend title="Speed" items={speedSteps} />
            <Legend title="Delay" items={delaySteps} />
            <Legend title="Bracket" items={bracketSteps} />
          </div>
        </ChartCard>
        <ChartCard title="States" subtitle="Async picks the right one from a request">
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(3, 1fr)' }}>
            <Loading label="Loading runs" />
            <Empty title="No runs">Nothing ran on this pattern.</Empty>
            <ErrorState error={new ApiError(500, 'The API answered 500')} onRetry={() => undefined} />
          </div>
        </ChartCard>
      </div>
    </View>
  )
}
