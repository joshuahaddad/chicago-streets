/** How one URL parameter is read and written. `undefined` and the fallback both leave it out of the URL. */
export type Param<T> = {
  parse(raw: string | null): T
  format(value: T): string | null
}

export type Schema = Record<string, Param<unknown>>
export type StateOf<S extends Schema> = { [K in keyof S]: S[K] extends Param<infer T> ? T : never }

/** The keys every view shares. A view's own parameters can't use them. */
export const SHARED_KEYS = ['day', 'rt', 'pid', 'sel'] as const

function param<T>(fallback: T, decode: (raw: string) => T | undefined, encode: (value: T) => string): Param<T> {
  let lastRaw: string | null = null
  let lastValue = fallback
  const fallbackText = fallback === undefined ? null : encode(fallback)
  return {
    parse(raw) {
      if (raw === null) return fallback
      if (raw !== lastRaw) {
        lastRaw = raw
        lastValue = decode(raw) ?? fallback
      }
      return lastValue
    },
    format(value) {
      if (value === undefined || value === null) return null
      const text = encode(value)
      return text === fallbackText ? null : text
    },
  }
}

const finite = (raw: string) => {
  const n = Number(raw)
  return raw !== '' && Number.isFinite(n) ? n : undefined
}
const short = (n: number) => String(Number(n.toFixed(5)))

function num(): Param<number | undefined>
function num(fallback: number): Param<number>
function num(fallback?: number): Param<number | undefined> {
  return param<number | undefined>(fallback, finite, (v) => short(v!))
}

function str(): Param<string | undefined>
function str(fallback: string): Param<string>
function str(fallback?: string): Param<string | undefined> {
  return param<string | undefined>(fallback, (raw) => raw, (v) => v!)
}

const bool = (fallback = false): Param<boolean> =>
  param(fallback, (raw) => (raw === '1' ? true : raw === '0' ? false : undefined), (v) => (v ? '1' : '0'))

const oneOf = <const T extends string>(values: readonly T[], fallback: NoInfer<T>): Param<T> =>
  param<T>(fallback, (raw) => values.find((v) => v === raw), (v) => v)

const NO_STRINGS: string[] = []
const list = (fallback: string[] = NO_STRINGS): Param<string[]> =>
  param(fallback, (raw) => (raw === '' ? [] : raw.split(',')), (v) => v.join(','))

/** Numbers with commas between: a domain (`range`), or a map camera. */
const numbers = <T extends readonly number[]>(length: number): Param<T | undefined> =>
  param<T | undefined>(
    undefined,
    (raw) => {
      const values = raw.split(',').map(finite)
      return values.length === length && values.every((v) => v !== undefined) ? (values as unknown as T) : undefined
    },
    (v) => v!.map(short).join(','),
  )

export const p = {
  num,
  str,
  bool,
  oneOf,
  list,
  range: () => numbers<readonly [number, number]>(2),
  /** A map camera as `lon,lat,zoom`. */
  camera: () => numbers<readonly [number, number, number]>(3),
}

/** A view's own parameters. Declare them once, outside the component. */
export function defineParams<S extends Schema>(schema: S): S {
  const clash = SHARED_KEYS.find((key) => key in schema)
  if (clash) throw new Error(`"${clash}" is shared by every view: read it with useScope or useSelection`)
  return schema
}

export function readParams<S extends Schema>(schema: S, search: string): StateOf<S> {
  const query = new URLSearchParams(search)
  return Object.fromEntries(Object.entries(schema).map(([key, codec]) => [key, codec.parse(query.get(key))])) as StateOf<S>
}

/** The query with some parameters changed and the rest left alone. */
export function writeParams<S extends Schema>(schema: S, search: string, patch: Partial<StateOf<S>>): string {
  const query = new URLSearchParams(search)
  for (const [key, value] of Object.entries(patch)) {
    const text = schema[key]?.format(value) ?? null
    if (text === null) query.delete(key)
    else query.set(key, text)
  }
  return toSearch(query)
}

/** A query string that keeps `,`, `:` and `/` readable. */
export function toSearch(query: URLSearchParams): string {
  const text = query.toString().replaceAll('%2C', ',').replaceAll('%3A', ':').replaceAll('%2F', '/')
  return text ? `?${text}` : ''
}
