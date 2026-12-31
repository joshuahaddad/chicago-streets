import { type StateOf, defineParams, p, toSearch } from '@/lib/params'
import { getLocation, navigate } from '@/lib/url'
import { type By, type MeasureId, measureIds } from './measures'

export const params = defineParams({
  m: p.oneOf(measureIds, 'no_label'),
  by: p.oneOf(['day-hour', 'route-hour', 'route-day'], 'day-hour'),
  hour: p.num(),
})
export type State = StateOf<typeof params>

type Place = { day?: string; rt?: string; hour?: number | undefined; m?: MeasureId; by?: By }

/** Change several of the day, route, hour and measure as one step of the back button. */
export function go(place: Place): void {
  const { path, search } = getLocation()
  const query = new URLSearchParams(search)
  for (const [key, value] of Object.entries(place)) {
    if (value === undefined) query.delete(key)
    else query.set(key, String(value))
  }
  navigate(path + toSearch(query))
}
