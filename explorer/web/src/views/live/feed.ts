import { useEffect, useState } from 'react'
import { json } from '@/lib/api'
import { fetchQuery } from '@/lib/query'

/** Longitude, latitude, epoch ms, feet along the pattern, pattern. */
export type TrailPing = [lon: number, lat: number, at: number, pdist: number, pid: number]

/** A bus's newest ping, and its pings of the ten minutes before it, oldest first. */
export type LiveBus = {
  vid: string
  tmstmp: number
  inserted_at: number
  lat: number
  lon: number
  hdg: number
  pid: number
  rt: string
  des: string
  pdist: number
  dly: boolean
  stsd: string | null
  stst: number | null
  trail: TrailPing[]
}

export type Picture = { newest_ping: number | null; newest_stored: number | null; buses: LiveBus[] }

type Answer = { now: number; read_at: number | null; error: string | null; picture: Picture | null }

const POLL_MS = 15_000
/** CTA's feed is asked about every 30 s, so a healthy one is never this old. */
export const STOPPED_AFTER_S = 90

export type Feed = {
  picture: Picture | null
  /** The server's clock now, in epoch ms. The browser's own may be wrong. */
  now: number
  /** When the picture was read from the database. */
  readAt: number | null
  error: string | undefined
}

/** The newest picture, asked for every 15 s while the page is in sight. A failure keeps the last one. */
export function useFeed(): Feed | undefined {
  const [last, setLast] = useState<{ answer: Answer; heardAt: number }>()
  const [silent, setSilent] = useState<string>()
  const [clock, setClock] = useState(() => performance.now())

  useEffect(() => {
    const abort = new AbortController()
    const ask = async () => {
      if (document.hidden) return
      try {
        const answer = await fetchQuery(json<Answer>('/api/live/buses', {}, 0), abort.signal)
        setLast({ answer, heardAt: performance.now() })
        setSilent(undefined)
      } catch (error) {
        if (!abort.signal.aborted) setSilent(error instanceof Error ? error.message : 'The API did not answer')
      }
      setClock(performance.now())
    }
    void ask()
    const poll = setInterval(ask, POLL_MS)
    const tick = setInterval(() => setClock(performance.now()), 1000)
    document.addEventListener('visibilitychange', ask)
    return () => {
      abort.abort()
      clearInterval(poll)
      clearInterval(tick)
      document.removeEventListener('visibilitychange', ask)
    }
  }, [])

  if (!last) return silent ? { picture: null, now: 0, readAt: null, error: silent } : undefined
  const { answer, heardAt } = last
  return { picture: answer.picture, now: answer.now + Math.max(0, clock - heardAt), readAt: answer.read_at, error: silent ?? answer.error ?? undefined }
}

export const secondsSince = (now: number, at: number) => Math.max(0, (now - at) / 1000)
