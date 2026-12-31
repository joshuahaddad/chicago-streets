import { formatDay } from '@/lib/time'
import { ink } from '@/lib/tokens'
import { type MeasureId, type Overview, against, colorOf, counted, family, groups, measureOf } from './measures'
import { go } from './state'
import styles from './health.module.css'

const HEIGHT = 16

/** One small square a day, oldest first, in the measure's own colours. */
function Strip({ overview, id, day }: { overview: Overview; id: MeasureId; day: string }) {
  const measure = measureOf(id)
  const of = new Map(overview.figures.filter((f) => f.measure === id).map((f) => [f.day, f]))
  const step = 100 / overview.days.length
  return (
    <svg className={styles.strip} viewBox={`0 0 100 ${HEIGHT}`} preserveAspectRatio="none" height={HEIGHT} aria-hidden>
      {overview.days.map((d, i) => {
        const figure = of.get(d.day)
        const known = figure !== undefined && figure.value !== null
        return (
          <g key={d.day} onClick={() => d.exported && go({ m: id, day: d.day })} data-on={d.exported || undefined}>
            <title>
              {formatDay(d.day)}: {known ? `${measure.format(figure.value)}, ${counted(id, figure)}` : d.exported ? 'not known' : 'no data'}
            </title>
            <rect x={i * step} y={0} width={step} height={HEIGHT} fill="transparent" />
            {known ? (
              <rect x={i * step + 0.4} y={2} width={step - 0.8} height={HEIGHT - 4} fill={colorOf(measure, figure.value!)} />
            ) : (
              <line x1={i * step + step / 2} x2={i * step + step / 2} y1={5} y2={HEIGHT - 5} stroke={ink.axis} strokeWidth={0.8} />
            )}
            {d.day === day && <rect x={i * step + 0.4} y={HEIGHT - 1.5} width={step - 0.8} height={1.5} fill={ink.selected} />}
          </g>
        )
      })}
    </svg>
  )
}

/** The size of a jump: `×4` its usual share, or a word where the usual one is nothing. */
function jump(id: MeasureId, value: number, usual: number): string {
  if (id === 'pings' || id === 'delay_median') return 'unusual'
  return usual > 0.0001 ? `×${value / usual < 10 ? (value / usual).toFixed(1) : Math.round(value / usual)}` : 'usually 0'
}

/** Every measure on every day, which is also how one is picked. */
export function Measures({ overview, chosen, day }: { overview: Overview; chosen: MeasureId; day: string }) {
  const { parent } = family(chosen)
  const first = overview.days[0]?.day
  const last = overview.days.at(-1)?.day
  return (
    <nav className={styles.measures} aria-label="Measures">
      <div className={styles.measureHead}>
        <span />
        <span className={styles.stripEnds}>
          <span>{first && formatDay(first).split(', ')[1]}</span>
          <span>{last && formatDay(last).split(', ')[1]}</span>
        </span>
        <span>{formatDay(day).split(', ')[1]}</span>
      </div>
      {groups.map(({ title, ids }) => (
        <section key={title} aria-label={title}>
          <h3>{title}</h3>
          <ul>
            {ids.map((id) => {
              const { value, usual, stands } = against(overview, id, day)
              return (
                <li key={id} data-on={id === parent || undefined}>
                  <button type="button" aria-pressed={id === parent} onClick={() => go({ m: id })}>
                    {measureOf(id).short ?? measureOf(id).label}
                  </button>
                  <Strip overview={overview} id={id} day={day} />
                  <span className={styles.measureValue}>
                    {measureOf(id).format(value).replace(' late', '').replace(' early', ' early')}
                    {stands && <em title="Worse than every other day of its kind">{jump(id, value!, usual!)}</em>}
                  </span>
                </li>
              )
            })}
          </ul>
        </section>
      ))}
    </nav>
  )
}
