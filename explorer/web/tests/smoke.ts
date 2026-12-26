/**
 * Opens every view in a real browser at desktop and iPad size, against the made-up API and the
 * production build, and fails on any console error, failed request or unmet check.
 *
 *   npm run build && npm run smoke -- --shots <folder>
 *
 * `--part desktop`, `--part ipad` and `--part flows` are the whole test between them. Each has its own
 * server and browser, so they can run at the same time.
 *
 * EXPLORER_URL points it at an app that is already running, instead of the build and the mock.
 * The basemap comes from the network. The browser is whichever Chromium Playwright has installed
 * for the version in package.json.
 */
import assert from 'node:assert/strict'
import { mkdir } from 'node:fs/promises'
import { join } from 'node:path'
import { parseArgs } from 'node:util'
import { type Page, chromium } from 'playwright-core'

const { values } = parseArgs({ options: { shots: { type: 'string' }, only: { type: 'string' }, part: { type: 'string' } } })
const PARTS = ['desktop', 'ipad', 'flows']
assert.ok(!values.part || PARTS.includes(values.part), `--part is one of ${PARTS.join(', ')}`)
const runs = (part: string) => !values.part || values.part === part
const SIZES = [
  { name: 'desktop', viewport: { width: 1440, height: 900 }, hasTouch: false },
  { name: 'ipad', viewport: { width: 1180, height: 820 }, hasTouch: true },
]
const RUN = '2026-01-07/9100/18000'
const ROUTES = {
  replay: '/replay',
  run: `/run/${RUN}?rt=F1`,
  timespace: '/timespace?rt=F1&pid=9011',
  compare: '/compare?rt=F2',
  'compare-pattern': '/compare?by=pattern&rt=F1&pid=9011&d=2026-01-06',
  'compare-trip': '/compare?by=trip&rt=F1&pid=9011',
  'compare-stop': '/compare?by=stop&rt=F1&stop=mock-9011-3',
  'compare-bus': '/compare?by=bus&bus=9100',
  health: '/health',
  live: '/live',
  flags: '/flags',
  kit: '/kit',
  'panel-run': `/replay?day=2026-01-07&rt=F1&pid=9011&sel=run:${RUN}`,
  'panel-stop': '/replay?day=2026-01-07&sel=stop:mock-9011-3',
  'panel-pattern': '/timespace?day=2026-01-05&rt=F1&pid=9011&sel=pattern:9011',
  'panel-missing': '/replay?day=2026-01-07&sel=run:2026-01-07/1/1',
  'no-such-page': '/nowhere',
}

async function serve(): Promise<{ origin: string; stop: () => Promise<void> }> {
  if (process.env.EXPLORER_URL) return { origin: process.env.EXPLORER_URL, stop: async () => undefined }
  const { startMock } = await import('../dev/mock-api.ts')
  const mock = await startMock()
  process.env.EXPLORER_API_URL = mock.url
  const { preview } = await import('vite')
  const app = await preview({ preview: { port: 0 }, logLevel: 'error' })
  const origin = app.resolvedUrls!.local[0]!.replace(/\/$/, '')
  return {
    origin,
    stop: async () => {
      await app.close()
      mock.server.close()
    },
  }
}

const problems: string[] = []
function watch(page: Page, where: () => string) {
  const expected = (text: string) => where().includes('missing') && text.includes('404')
  page.on('console', (message) => {
    if (message.type() === 'error' && !expected(message.text())) problems.push(`${where()}: ${message.text()}`)
  })
  page.on('pageerror', (error) => problems.push(`${where()}: ${error.stack ?? error.message}`))
}

/** The map's own canvas and deck.gl's have to hold more than one colour each. */
async function mapIsDrawn(page: Page) {
  await page.locator('.map').scrollIntoViewIfNeeded()
  await page.waitForTimeout(4000)
  const shot = await page.locator('.map-canvas').screenshot()
  const colours = await page.evaluate(async (bytes) => {
    const bitmap = await createImageBitmap(new Blob([new Uint8Array(bytes)]))
    const canvas = new OffscreenCanvas(bitmap.width, bitmap.height)
    const ctx = canvas.getContext('2d')!
    ctx.drawImage(bitmap, 0, 0)
    const { data } = ctx.getImageData(0, 0, bitmap.width, bitmap.height)
    const seen: Record<string, number> = {}
    for (let i = 0; i < data.length; i += 4) {
      const key = `${data[i]},${data[i + 1]},${data[i + 2]}`
      seen[key] = (seen[key] ?? 0) + 1
    }
    return { distinct: Object.keys(seen).length, late: seen['192,122,34'] ?? 0 }
  }, [...shot])
  assert.ok(colours.distinct > 200, `the basemap is blank: ${colours.distinct} colours`)
  assert.ok(colours.late > 20, 'the late bus of the kit page is not on the map')
}

async function flows(page: Page, origin: string) {
  const at = () => page.evaluate(() => location.pathname + location.search)
  const settled = () => page.waitForTimeout(600)

  await page.goto(`${origin}/`)
  await page.waitForURL(/\/replay\?day=2026-01-07$/)

  await page.getByRole('button', { name: /^Route/ }).click()
  await page.keyboard.type('F3')
  await page.keyboard.press('Enter')
  assert.equal(await at(), '/replay?day=2026-01-07&rt=F3')
  await page.getByRole('button', { name: /^Pattern/ }).click()
  await page.getByRole('option', { name: /9032 Westbound/ }).click()
  assert.equal(await at(), '/replay?day=2026-01-07&rt=F3&pid=9032')
  await page.getByRole('button', { name: 'Day before' }).click()
  assert.equal(await at(), '/replay?day=2026-01-06&rt=F3&pid=9032')

  await page.getByRole('link', { name: 'Time-space' }).click()
  assert.equal(await at(), '/timespace?day=2026-01-06&rt=F3&pid=9032')
  await page.goBack()
  await page.goBack()
  assert.equal(await at(), '/replay?day=2026-01-07&rt=F3&pid=9032')

  await page.goto(`${origin}${ROUTES['panel-run']}`)
  const panel = page.getByRole('complementary', { name: 'Details' })
  await panel.getByText('Mock East Terminal').waitFor()
  await panel.getByRole('button', { name: 'Flag' }).click()
  await page.keyboard.type('made-up note')
  await panel.getByText('Stale ping').click()
  await panel.getByRole('button', { name: 'Save flag' }).click()
  await panel.getByText('made-up note').waitFor()
  const flags = await page.evaluate(async () => (await fetch('/api/flags')).json())
  assert.equal(flags.length, 1)
  assert.deepEqual(flags[0].target, { type: 'run', id: RUN })
  assert.equal(flags[0].kind, 'stale ping')
  assert.equal(flags[0].url, ROUTES['panel-run'])
  await panel.getByRole('button', { name: '9011' }).click()
  await panel.getByText('Median run time').waitFor()
  await page.keyboard.press('Escape')
  assert.equal(await panel.count(), 0)
  await page.goBack()
  await panel.getByRole('heading', { name: 'Pattern 9011' }).waitFor()

  const { pings } = await page.evaluate(async (run) => (await fetch(`/api/run/${run}`)).json(), RUN)
  await page.goto(`${origin}/run/${RUN}?rt=F1&ping=${pings[30].tmstmp}`)
  const fields = page.locator('.data-card dl > div')
  await fields.first().waitFor()
  assert.deepEqual((await fields.allInnerTexts()).slice(1).map((text) => text.replace(/\s+/g, ' ').trim()), [
    'Status Backward', 'Current Position 9,000 ft', 'Last Position 11,600 ft', 'Dist Traveled -2,600 ft', 'mph -59 mph',
  ])

  await page.goto(`${origin}/kit`)
  const slider = page.getByRole('slider', { name: 'Time' })
  await slider.focus()
  const steps = await page.evaluate(() => history.length)
  for (let i = 0; i < 150; i++) await page.keyboard.press('ArrowRight')
  await settled()
  assert.equal(await at(), '/kit?t=25950')
  assert.equal(await page.evaluate(() => history.length), steps)

  await page.goto(`${origin}/kit?pings=0&cam=-87.7,41.91,13`)
  await page.waitForTimeout(2000)
  const map = (await page.locator('.map-canvas').boundingBox())!
  const middle = [map.x + map.width / 2, map.y + map.height / 2] as const
  await page.mouse.move(...middle)
  await page.getByRole('tooltip').getByText('Made-up stop 1', { exact: true }).waitFor()
  await page.mouse.click(...middle)
  await page.waitForURL(/stop=fake-1$/)
  await page.mouse.move(middle[0] + 60, middle[1] + 60)
  await page.mouse.down()
  await page.mouse.move(middle[0] + 120, middle[1] + 30, { steps: 5 })
  await page.mouse.up()
  await page.waitForTimeout(1500)
  const moved = await at()
  assert.match(moved, /cam=-87\.7\d+,41\.9\d+,13&/)
  await page.reload()
  await page.waitForTimeout(1500)
  assert.equal(await at(), moved)
  await page.goto(`${origin}/kit?t=25950`)

  const plot = page.getByRole('application', { name: /250 made-up runs/ })
  await plot.focus()
  await page.keyboard.press('ArrowRight')
  await page.getByRole('tooltip').getByText('run 1', { exact: true }).waitFor()
  await page.keyboard.press('+')
  await settled()
  assert.match(await at(), /tx=[\d.]+,[\d.]+&ty=/)
  await page.keyboard.press('0')
  await settled()
  assert.equal(await at(), '/kit?t=25950')

  const table = page.getByRole('grid', { name: 'Made-up runs' })
  await table.getByRole('button', { name: /Pings/ }).click()
  await table.focus()
  await page.keyboard.press('End')
  await table.locator('[aria-rowindex="20001"]').waitFor()
  assert.ok((await table.getByRole('row').count()) < 60)
}

const { origin, stop } = await serve()
if (values.shots) await mkdir(values.shots, { recursive: true })
const browser = await chromium.launch({ args: ['--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--ignore-gpu-blocklist'] })
try {
  for (const { name, ...options } of SIZES) {
    const flowsHere = name === 'desktop' && runs('flows') && !values.only && !process.env.EXPLORER_URL
    if (!runs(name) && !flowsHere) continue
    const context = await browser.newContext(options)
    context.setDefaultTimeout(30_000)
    const page = await context.newPage()
    let route = ''
    watch(page, () => `${name} ${route}`)
    for (const [id, path] of Object.entries(ROUTES)) {
      if (!runs(name) || (values.only && !id.includes(values.only))) continue
      route = id
      await page.goto(origin + path, { waitUntil: 'load' })
      await page.waitForTimeout(700)
      assert.equal(await page.getByRole('main').count(), 1)
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)
      assert.ok(overflow <= 0, `${name} ${id} is ${overflow}px too wide`)
      if (id === 'kit') await mapIsDrawn(page)
      if (values.shots) await page.screenshot({ path: join(values.shots, `${name}-${id}.png`) })
      if (id === 'kit' && values.shots) {
        const body = page.locator('.view-body')
        for (const [part, top] of [['kit-2', 720], ['kit-3', 1500]] as const) {
          await body.evaluate((element, to) => element.scrollTo(0, to), top)
          await page.waitForTimeout(200)
          await page.screenshot({ path: join(values.shots, `${name}-${part}.png`) })
        }
      }
    }
    if (flowsHere) {
      route = 'flows'
      await flows(page, origin)
    }
    await context.close()
  }
} finally {
  await browser.close()
  await stop()
}
if (problems.length > 0) {
  console.error(problems.join('\n'))
  process.exit(1)
}
console.log(`${values.part ?? 'Every part'}: no console errors`)
