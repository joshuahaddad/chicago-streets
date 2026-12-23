import { useSyncExternalStore } from 'react'

/** The playhead. It moves 60 times a second, so it lives here and reaches the URL more slowly. */
export type ClockState = { s: number; playing: boolean }

let state: ClockState = { s: 0, playing: false }
const listeners = new Set<() => void>()

export const clock = {
  get: () => state,
  set(patch: Partial<ClockState>) {
    const next = { ...state, ...patch }
    if (next.s === state.s && next.playing === state.playing) return
    state = next
    for (const listener of listeners) listener()
  },
  subscribe(listener: () => void) {
    listeners.add(listener)
    return () => {
      listeners.delete(listener)
    }
  },
}

export const useClock = () => useSyncExternalStore(clock.subscribe, clock.get)
export const usePlaying = () => useSyncExternalStore(clock.subscribe, () => state.playing)
/** The hour the playhead is in, which changes once an hour and not at each frame. */
export const useHour = () => useSyncExternalStore(clock.subscribe, () => Math.floor(state.s / 3600))
