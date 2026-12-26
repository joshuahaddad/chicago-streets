import { defineParams, p } from '@/lib/params'

export const params = defineParams({
  by: {
    ...p.str(),
    parse: (raw: string | null) => (raw === 'pattern' || raw === 'trip' || raw === 'stop' || raw === 'bus' ? raw : undefined),
  },
  /** The day set against the others. */
  d: p.str(),
  kind: p.oneOf(['weekday', 'saturday', 'sunday'], 'weekday'),
  show: p.oneOf(['typical', 'spread', 'against'], 'typical'),
  /** The stretch of the pattern its travel times are over: the whole of it, or one segment. */
  seg: p.num(),
  start: p.num(),
  stop: p.str(),
  bus: p.str(),
})
