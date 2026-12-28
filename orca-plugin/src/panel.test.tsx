// `orca plugin test .` runs this in Node with the same runtime and checks Orca uses.
import { assert, mockHost, mount, test } from 'orca/testing'
import * as panel from './panel'
import { EMPTY, parseCache } from './quotes'
import { sampleCache } from './sample'

const fresh = () => parseCache(sampleCache(new Date()), Date.now())
const stale = () => parseCache(sampleCache(new Date(Date.now() - 3_600_000)), Date.now())

test('lists quotes by market with their change', async () => {
  const view = await mount(panel, { host: mockHost({ requests: { 'quotes.get': fresh() } }) })

  for (const text of ['Gold and commodities', 'Hong Kong', 'XAU', '3,675.54', '▲0.5%', 'Tencent', '▼0.6%', /Overnight/, /Open/, '· Closed', 'no data']) {
    assert.ok(view.find({ text }), `missing "${text}"`)
  }
  // Nothing to act on while the daemon is healthy.
  assert.equal(view.find({ text: 'Start daemon' }), null)
  assert.deepEqual(view.errors, [])
  assert.deepEqual(view.warnings, [])
  assert.deepEqual(view.refusals, [])
  await view.unmount()
})

test('offers to start the daemon when prices are out of date', async () => {
  const started: string[] = []
  const host = mockHost({
    requests: {
      'quotes.get': stale(),
      'daemon.start': () => {
        started.push('start')
        return { ok: true, message: 'Started ticker-watch daemon pid=4242' }
      }
    }
  })
  const view = await mount(panel, { host })
  assert.ok(view.summary().includes('Callout warning "Prices are out of date"'))

  await view.press({ text: 'Start daemon' })
  assert.deepEqual(started, ['start'])
  assert.ok(view.find({ text: 'Started ticker-watch daemon pid=4242' }))

  // The worker reads the fresh cache and posts it: the warning goes away.
  await view.post('quotes.changed', fresh())
  assert.deepEqual(view.summary().filter((line) => line.startsWith('Callout warning')), [])
  await view.unmount()
})

test('shows an empty state before the daemon has ever run', async () => {
  const view = await mount(panel, { host: mockHost({ requests: { 'quotes.get': EMPTY } }) })

  assert.ok(view.summary().includes('EmptyState "No quotes yet"'))
  assert.ok(view.find({ text: 'Start daemon' }))
  await view.unmount()
})

test('edit mode adds and removes symbols through the worker', async () => {
  const calls: string[] = []
  const host = mockHost({
    requests: {
      'quotes.get': fresh(),
      'watchlist.add': ({ symbol }) => {
        calls.push(`add ${symbol}`)
        return { ok: true, message: `Added ${symbol.toUpperCase()} (us)` }
      },
      'watchlist.remove': ({ symbol }) => {
        calls.push(`remove ${symbol}`)
        return { ok: true, message: `Removed ${symbol}` }
      }
    }
  })
  const view = await mount(panel, { host })
  assert.equal(view.find({ label: 'Add a symbol' }), null)

  await view.toggle({ label: 'Edit' })
  await view.type({ label: 'Add a symbol' }, 'msft', { submit: true })
  assert.deepEqual(calls, ['add msft'])
  assert.ok(view.find({ text: 'Added MSFT (us)' }))
  assert.equal(view.valueOf({ label: 'Add a symbol' }), '')

  await view.press({ label: 'Remove 0700.HK' })
  assert.deepEqual(calls, ['add msft', 'remove 0700.HK'])

  // Not a symbol: refused in the panel, the worker is not asked.
  await view.type({ label: 'Add a symbol' }, 'not a symbol', { submit: true })
  assert.deepEqual(calls, ['add msft', 'remove 0700.HK'])
  assert.ok(view.find({ text: 'Type a symbol such as AAPL, 700, GOLD or BTC.' }))
  assert.deepEqual(view.errors, [])
  await view.unmount()
})

test('a worker failure is shown instead of a spinner forever', async () => {
  const view = await mount(panel, { host: mockHost({ requests: {} }) })

  assert.deepEqual(view.summary(), ['Callout danger "Ticker Watch could not load"'])
  assert.ok(view.find({ text: /quotes\.get/ }))
  await view.unmount()
})
