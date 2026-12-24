import assert from 'node:assert/strict'
import { test } from 'node:test'
import { outagesIn } from '../../explorer/web/src/views/replay/outages.ts'

test('an outage is a stretch with 30% of the buses silent, and at least 5', () => {
  const counts = { from: 100, to: 220, step: 20, reporting: [100, 69, 10, 0, 90, 4, 100], quiet: [10, 31, 90, 0, 10, 4, 0] }
  assert.deepEqual(outagesIn(counts), [{ from: 120, to: 160, share: 0.9 }])
})
