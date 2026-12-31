import { useEffect, useMemo, useRef } from 'react'
import type { RunId } from '@/lib/types'
import { useApi } from '@/lib/useApi'
import { clock, useHour, usePlaying } from './clock.ts'
import { type Chunk, type LineSet, type Scope, chunkOf, isWholeCity, lineSetOf, replayApi } from './data.ts'

const DEFAULT_S = 8 * 3600
const WRITE_MS = 1000

/** The pings round the playhead. `chunk` is undefined while they load. The next hour loads ahead of time. */
export function usePings(day: string, scope: Scope, lines: LineSet | undefined) {
  const hour = useHour()
  const playing = usePlaying()
  const city = isWholeCity(scope)
  const now = useApi(lines ? replayApi.pings(day, scope, hour) : null)
  const ahead = useApi(lines && city && playing ? replayApi.pings(day, scope, hour + 1) : null)
  useEffect(() => {
    if (ahead.data && !ahead.stale && lines) chunkOf(ahead.data, lines)
  }, [ahead.data, ahead.stale, lines])
  const chunk = useMemo(() => (now.data && !now.stale && lines ? chunkOf(now.data, lines) : undefined), [now.data, now.stale, lines])
  return { chunk, error: now.error, reload: now.reload }
}

export type Run = { chunk: Chunk; lines: LineSet; from: number; to: number }

/** Every ping of the chosen run, whatever the view is filtered to. */
export function useRun(run: RunId | undefined): Run | undefined {
  const pings = useApi(run ? replayApi.runPings(run) : null, { keep: false })
  const lines = useApi(run ? replayApi.runLines(run) : null, { keep: false })
  return useMemo(() => {
    if (!pings.data || !lines.data || pings.data.numRows === 0) return undefined
    const lineSet = lineSetOf(lines.data)
    const chunk = chunkOf(pings.data, lineSet)
    return { chunk, lines: lineSet, from: chunk.track.s[0]!, to: chunk.track.s.at(-1)! }
  }, [pings.data, lines.data])
}

/**
 * Keeps the playhead and the URL's `t` the same. Without a `t` it starts at the chosen run's first
 * ping, or at 08:00, and the URL is left alone until the playhead moves.
 */
export function useClockInUrl(t: number | undefined, runFrom: number | undefined, write: (t: number) => void) {
  const written = useRef<number>(undefined)
  const start = t ?? runFrom ?? DEFAULT_S

  useEffect(() => {
    if (start === written.current) return
    written.current = start
    clock.set({ s: start })
  }, [start])

  useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | undefined
    const save = () => {
      timer = undefined
      const s = Math.round(clock.get().s)
      if (s === written.current) return
      written.current = s
      write(s)
    }
    const stop = clock.subscribe(() => {
      if (clock.get().playing) timer ??= setTimeout(save, WRITE_MS)
      else {
        clearTimeout(timer)
        save()
      }
    })
    return () => {
      stop()
      clearTimeout(timer)
      clock.set({ playing: false })
    }
  }, [write])
}

/** Moves the playhead while it plays, `speed` seconds a second. It waits while pings load, and stops at the end. */
export function usePlayback(speed: number, ready: boolean, domain: readonly [number, number] | undefined) {
  const playing = usePlaying()
  useEffect(() => {
    if (!playing || !ready || !domain) return
    let last = performance.now()
    let request = requestAnimationFrame(function step(now) {
      const s = clock.get().s + (Math.min(100, Math.max(0, now - last)) / 1000) * speed
      last = now
      clock.set(s >= domain[1] ? { s: domain[1], playing: false } : { s })
      request = requestAnimationFrame(step)
    })
    return () => cancelAnimationFrame(request)
  }, [playing, ready, speed, domain])
}
