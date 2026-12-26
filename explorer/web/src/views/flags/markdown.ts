import { parseRunId } from '@/lib/links'
import { formatDateTime, formatDay, formatServiceTime } from '@/lib/time'
import type { Flag, FlagTarget } from '@/lib/types'

/** What a flag points at, as a person says it. */
export function targetName({ type, id }: FlagTarget): string {
  if (type === 'run') {
    const run = parseRunId(id)
    return run ? `Bus ${run.vid}, ${formatDay(run.day)}, ${formatServiceTime(run.stst)} run` : `Run ${id}`
  }
  if (type === 'other') return `${id[0]?.toUpperCase() ?? ''}${id.slice(1)} view`
  return `${type[0]!.toUpperCase()}${type.slice(1)} ${id}`
}

/** A code span that holds any text, backticks included. */
const code = (text: string) => {
  const fence = '`'.repeat(Math.max(0, ...(text.match(/`+/g) ?? []).map((run) => run.length)) + 1)
  return fence.length > 1 ? `${fence} ${text} ${fence}` : `\`${text}\``
}

/** The flags as a Markdown list. Links are paths, so where the explorer runs isn't pasted along. */
export const toMarkdown = (flags: Flag[]): string =>
  flags
    .map(({ kind, note, target, url, created_at }) => {
      const lines = [`- **${kind}**, ${targetName(target)} (flagged ${formatDateTime(created_at)})`]
      if (note) lines.push(...note.split(/\r\n|[\n\r\u2028\u2029]/).map((line) => (line.trim() ? `  ${line}` : '')))
      if (note) lines.push('')
      lines.push(`  ${code(url)}`)
      return lines.join('\n')
    })
    .join('\n') + '\n'
