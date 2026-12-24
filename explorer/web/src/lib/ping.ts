import type { Verdict } from './tokens.ts'

/** A ping as any view has it. `at` is epoch ms, and `speed_mph` the API's, null for a ping that wasn't kept. */
export type Reading = { at: number; pid: number; pdist: number; verdict: Verdict; speed_mph: number | null }

/** The numbers on a ping's card, null where there is nothing to say. */
export type PingFacts = { at: number; verdict: Verdict; pdist: number; last: number | null; feet: number | null; mph: number | null }

export const MPH = 3600 / 5280 // Feet a second to miles an hour.

/** A ping's `pdist` against that of `kept`, the last kept ping before it. Two patterns' `pdist` can't be compared. */
export function pingFacts({ at, pid, pdist, verdict, speed_mph }: Reading, kept: Omit<Reading, 'verdict' | 'speed_mph'> | undefined): PingFacts {
  if (kept?.pid !== pid) return { at, verdict, pdist, last: null, feet: null, mph: speed_mph }
  const feet = pdist - kept.pdist
  return { at, verdict, pdist, last: kept.pdist, feet, mph: (feet / ((at - kept.at) / 1000)) * MPH }
}
