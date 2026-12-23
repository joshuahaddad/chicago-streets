import { DataType, type Table, TimeUnit, tableFromIPC } from 'apache-arrow'

export type { Table }

export const readArrow = (response: Response): Promise<Table> => tableFromIPC(response)

function columnOf(table: Table, name: string) {
  const column = table.getChild(name)
  if (!column) throw new Error(`No column "${name}". There are: ${table.schema.fields.map((f) => f.name).join(', ')}`)
  return column
}

/** Whether a chunk's raw values are the numbers themselves, with no unit to convert. */
const isPlain = (type: DataType) =>
  DataType.isInt(type) ||
  (DataType.isFloat(type) && type.precision > 0) ||
  (DataType.isTimestamp(type) && type.unit === TimeUnit.MILLISECOND)

/** A numeric or time column as plain numbers (times in epoch ms), with NaN where it is null. */
export function numbers(table: Table, name: string): Float64Array {
  const column = columnOf(table, name)
  const out = new Float64Array(column.length)
  let row = 0
  for (const chunk of column.data) {
    const plain = isPlain(chunk.type)
    const values = chunk.values as ArrayLike<number | bigint>
    for (let i = 0; i < chunk.length; i++, row++) {
      if (chunk.nullCount > 0 && !chunk.getValid(i)) out[row] = Number.NaN
      else out[row] = Number(plain ? values[i] : column.get(row))
    }
  }
  return out
}

/** A text column, dictionary-encoded or not. */
export function strings(table: Table, name: string): (string | null)[] {
  const column = columnOf(table, name)
  return Array.from({ length: column.length }, (_, i) => {
    const value: unknown = column.get(i)
    return value === null || value === undefined ? null : String(value)
  })
}

/**
 * Where each run of equal values starts and ends, for a table sorted by those columns:
 * `[{ start: 0, end: 120 }, …]`. Use it to cut a sorted pings table into its runs.
 */
export function groups(...columns: ArrayLike<unknown>[]): { start: number; end: number }[] {
  const length = columns[0]?.length ?? 0
  const out: { start: number; end: number }[] = []
  let start = 0
  for (let i = 1; i <= length; i++) {
    if (i < length && columns.every((c) => c[i] === c[i - 1])) continue
    out.push({ start, end: i })
    start = i
  }
  return out
}
