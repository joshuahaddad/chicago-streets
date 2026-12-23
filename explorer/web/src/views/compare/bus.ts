type Span = { day: string; from: number; to: number }
export type Lane = { lane: number; lanes: number; overlaps: boolean }

/**
 * Where to draw each run so that runs at the same time on the same day are beside each other. `lanes` is how many
 * share the space, and 1 for a run on its own. `overlaps` also counts a run of the day before that hadn't ended. The
 * spans are in order of their start.
 */
export function lanesOf(spans: Span[]): Lane[] {
  const out: Lane[] = []
  let cluster: number[] = []
  let ends: number[] = []
  let last = -Infinity
  let longest = 0
  const close = () => {
    for (const i of cluster) out[i]!.lanes = ends.length
    cluster = []
    ends = []
  }
  spans.forEach((span, i) => {
    if (spans[i - 1]?.day !== span.day || span.from >= last) {
      close()
      last = -Infinity
    }
    const free = ends.findIndex((end) => end <= span.from)
    const lane = free >= 0 ? free : ends.length
    ends[lane] = span.to
    const crossed = cluster.filter((k) => spans[k]!.to > span.from)
    for (const k of crossed) out[k]!.overlaps = true
    out.push({ lane, lanes: 1, overlaps: crossed.length > 0 })
    if (spans[longest]!.day !== span.day && spans[longest]!.to > span.from) {
      out[longest]!.overlaps = true
      out[i]!.overlaps = true
    }
    if (span.to > spans[longest]!.to) longest = i
    cluster.push(i)
    last = Math.max(last, span.to)
  })
  close()
  return out
}
