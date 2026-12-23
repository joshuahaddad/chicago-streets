import { useRef, useState } from 'react'
import { json } from '@/lib/api'
import { useSize } from '@/lib/dom'
import { formatCompact, formatNumber, formatPercent } from '@/lib/format'
import { viewHref } from '@/lib/links'
import { formatServiceTime } from '@/lib/time'
import { heatRamp, ink } from '@/lib/tokens'
import { useApi } from '@/lib/useApi'
import { Async, Empty } from '@/ui/Async'
import { ChartCard } from '@/ui/Card'
import { Link } from '@/ui/Link'
import { Tooltip, TooltipRows } from '@/ui/Tooltip'
import { type Measure, type MeasureId, type Overview, type ShapeData, type ShapeName, against, measureOf, shapes } from './measures'
import { placeName } from './Behind'
import styles from './health.module.css'

const PLAIN = heatRamp[3]
const BAD = heatRamp[6]
const HEIGHT = 168
const FOOT = 34
const HEAD = 16

const tight = new Intl.NumberFormat('en-US', { notation: 'compact', maximumFractionDigits: 0 })

const isBad = (over: Measure['over'], from: number | undefined, to: number | undefined) =>
  over !== undefined && ((from ?? -Infinity) >= over.edge || (over.both === true && (to ?? Infinity) <= -over.edge))

function binName(name: ShapeName, edges: number[], i: number): string {
  const { edge } = shapes[name]
  const [from, to] = [edges[i - 1], edges[i]]
  if (from === undefined) return name === 'delay' ? `over ${edge(-to!)} early` : to === 0 ? edge(0) : `up to ${edge(to!)}`
  if (to === undefined) return name === 'delay' ? `over ${edge(from)} late` : `over ${edge(from)}`
  return `${edge(from)} to ${edge(to)}`
}

/** Counts by bin on a log scale, so 60 impossible values show beside 300,000 likely ones. */
function Bars({ data, name, over, kind }: { data: ShapeData; name: ShapeName; over: Measure['over']; kind: string }) {
  const box = useRef<HTMLDivElement>(null)
  const { width } = useSize(box)
  const [active, setActive] = useState<{ bin: number; x: number; y: number } | null>(null)
  const { bins, edges } = data
  const step = width / bins.length
  const top = Math.log10(Math.max(10, ...bins.flatMap((b) => [b.count, b.usual ?? 0]))) + 0.4
  const height = (count: number) => (count < 0.5 ? 0 : ((Math.log10(count) + 0.4) / top) * HEIGHT)
  const crowded = step < 46
  return (
    <div ref={box} className={styles.shape}>
      <svg width={width} height={HEAD + HEIGHT + FOOT} role="img" aria-label={`${shapes[name].title}: ${bins.map((b, i) => `${binName(name, edges, i)} ${b.count}`).join(', ')}`} onPointerLeave={() => setActive(null)}>
        {bins.map(({ count, usual }, i) => {
          const h = height(count)
          const bad = isBad(over, edges[i - 1], edges[i])
          return (
            <g key={binName(name, edges, i)} onPointerMove={(e) => setActive({ bin: i, x: e.clientX, y: e.clientY })}>
              <rect x={i * step} y={0} width={step} height={HEAD + HEIGHT} fill={active?.bin === i ? '#f6f8fa' : 'transparent'} />
              <rect x={i * step + 1.5} y={HEAD + HEIGHT - h} width={Math.max(0, step - 3)} height={h} fill={bad ? BAD : PLAIN} />
              {usual !== null && usual >= 0.5 && (
                <line x1={i * step} x2={(i + 1) * step} y1={HEAD + HEIGHT - height(usual)} y2={HEAD + HEIGHT - height(usual)} stroke={ink.text} strokeWidth={2} />
              )}
              <text x={(i + 0.5) * step} y={HEAD + HEIGHT - Math.max(h, usual === null ? 0 : height(usual)) - 5} textAnchor="middle" className={styles.barCount}>
                {count === 0 ? '' : crowded ? tight.format(count) : formatCompact(count)}
              </text>
              {i > 0 && (
                <>
                  <line x1={i * step} x2={i * step} y1={HEAD + HEIGHT} y2={HEAD + HEIGHT + 4} stroke={ink.axis} />
                  {(!crowded || i % 2 === 1) && (
                    <text x={i * step} y={HEAD + HEIGHT + 16} textAnchor="middle" className={styles.edge}>
                      {shapes[name].edge(edges[i - 1]!)}
                    </text>
                  )}
                </>
              )}
            </g>
          )
        })}
        <line x1={0} x2={width} y1={HEAD + HEIGHT + 0.5} y2={HEAD + HEIGHT + 0.5} stroke={ink.axis} />
        {name === 'delay' && (
          <>
            <text x={0} y={HEAD + HEIGHT + 32} className={styles.edge}>← early</text>
            <text x={width} y={HEAD + HEIGHT + 32} textAnchor="end" className={styles.edge}>late →</text>
          </>
        )}
      </svg>
      {active && (
        <Tooltip x={active.x} y={active.y}>
          <TooltipRows
            title={binName(name, edges, active.bin)}
            rows={[
              { label: `${shapes[name].of}, ${formatPercent(bins[active.bin]!.count / data.count, 2)}`, value: formatNumber(bins[active.bin]!.count) },
              ...(bins[active.bin]!.usual === null ? [] : [{ label: `on a usual ${kind}`, value: formatNumber(bins[active.bin]!.usual) }]),
            ]}
          />
        </Tooltip>
      )}
    </div>
  )
}

function Ends({ data, name, day }: { data: ShapeData; name: ShapeName; day: string }) {
  const end = (which: 'least' | 'most') => {
    const it = data[which]
    if (!it) return null
    return (
      <span>
        {name === 'delay' ? (which === 'least' ? 'Earliest' : 'Latest') : which === 'least' ? 'Least' : 'Most'}{' '}
        <strong>{shapes[name].value(it.value)}</strong>,{' '}
        <Link href={viewHref('run', { rt: it.rt, sel: { type: 'run', day, vid: it.vid, stst: it.stst } })}>
          route {it.rt}, bus {it.vid}, {formatServiceTime(it.stst)}
        </Link>
      </span>
    )
  }
  return (
    <p className={styles.ends}>
      {name === 'delay' && end('least')}
      {end('most')}
    </p>
  )
}

/** The chosen measure's own value over the whole day, tail and all. */
export function Shape({ id, day, rt, kind }: { id: MeasureId; day: string; rt: string | undefined; kind: string }) {
  const { shape: name, over } = measureOf(id)
  const result = useApi(name ? json<ShapeData>('/api/health/shape', { name, day, rt }) : null)
  if (!name) return null
  const { title, of, without } = shapes[name]
  const data = result.data
  return (
    <ChartCard
      title={title}
      subtitle={
        <>
          {placeName(day, null, rt)}. {data ? `${formatNumber(data.count)} ${of}` : ' '}
          {data && data.without > 0 && without ? `; ${formatNumber(data.without)} more ${without}` : ''}. Log scale
          {data?.bins.some((b) => (b.usual ?? 0) >= 0.5) ? `; the black line is a usual ${kind}’s shape` : ''}.
        </>
      }
    >
      <Async result={result} label="Loading the shape" isEmpty={(d) => d.count === 0} empty={<Empty title={`No ${of} that day`} />}>
        {(d) => (
          <>
            <Bars data={d} name={name} over={over} kind={kind} />
            <Ends data={d} name={name} day={day} />
          </>
        )}
      </Async>
    </ChartCard>
  )
}

/** For trips, which have no value to spread: how much is known about the ones with no run. */
export function Evidence({ overview, day, rt }: { overview: Overview; day: string; rt: string | undefined }) {
  const figure = (id: MeasureId) => overview.figures.find((f) => f.measure === id && f.day === day)
  const all = figure('missing')
  const rows = [
    { id: 'missing_heard', name: 'No sign of it', text: 'The route was heard while it was due, and no bus was on it. The likeliest not to have run, but not proof.' },
    { id: 'missing_silent', name: 'Route silent', text: 'Nothing was heard from the route while it was due, so it may have run unseen.' },
    { id: 'missing_maybe', name: 'May have run', text: 'A run with no trip starts just when this one would. It may be the match that failed.' },
  ] as const
  return (
    <ChartCard title="Missing isn’t cancelled" subtitle={`${placeName(day, null, rt)}. ${formatNumber(all?.bad)} of ${formatNumber(all?.of)} scheduled trips have no run matched to them.`}>
      <ul className={styles.evidence}>
        {rows.map(({ id, name, text }) => {
          const bad = figure(id)?.bad ?? 0
          const { usual } = against(overview, id, day)
          return (
            <li key={id}>
              <strong className="num">{formatNumber(bad)}</strong>
              <div>
                <div className={styles.evidenceBar}>
                  <span style={{ width: `${all?.bad ? (bad / all.bad) * 100 : 0}%`, background: PLAIN }} />
                </div>
                <b>{name}</b> <span className="muted">{text}</span>
                {usual !== null && all?.of ? <span className="muted"> Usually about {formatNumber(usual * all.of)}.</span> : null}
              </div>
            </li>
          )
        })}
      </ul>
    </ChartCard>
  )
}
