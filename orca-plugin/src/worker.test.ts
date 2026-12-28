// Runs src/worker.ts's activate(orca) with the orca object Orca passes, over a mock host,
// against a real cache file in a temp folder.
import { mkdtemp, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { afterEach, assert, beforeEach, mockHost, mountWorker, test } from 'orca/testing'
import { sampleCache } from './sample'
import * as main from './worker'

let dir = ''
let cachePath = ''

beforeEach(async () => {
  dir = await mkdtemp(join(tmpdir(), 'ticker-watch-plugin-'))
  cachePath = join(dir, 'latest.json')
})
afterEach(async () => {
  // A test that failed midway left the worker's timer running, which keeps Node from exiting.
  main.deactivate()
  await rm(dir, { recursive: true, force: true })
})

type Update = { id: string; text?: string; tone?: string; visible?: boolean }
const updates = (host: ReturnType<typeof mockHost>) => host.callsOf('statusBar.update') as Update[]

test('reads the cache, fills the status bar and answers the panel', async () => {
  // One page of quotes: with more, the clock decides which page is showing.
  const cache = JSON.parse(sampleCache(new Date()))
  cache.quotes = cache.quotes.slice(0, 2)
  await writeFile(cachePath, JSON.stringify(cache), 'utf8')
  const host = mockHost({ settings: { cachePath, statusBarSymbols: 2 } })
  const worker = await mountWorker(main, { host })

  const snapshot = await worker.request('quotes.get')
  assert.equal(snapshot.state, 'ok')
  assert.equal(snapshot.quotes.length, 2)

  const shown = updates(host)
  // Two items visible, the other two hidden; each sent once, not once per tick.
  assert.equal(shown.length, 4)
  assert.deepEqual(shown.map((update) => update.visible), [true, true, false, false])
  assert.equal(shown.filter((update) => update.visible).every((update) => /\d/.test(update.text ?? '')), true)
  assert.equal(worker.posts.length, 1)
  assert.equal(worker.posts[0].event, 'quotes.changed')
  assert.deepEqual(worker.refusals, [])
  await worker.deactivate()
})

test('a missing cache is reported, then picked up once the daemon writes it', async () => {
  const host = mockHost({ settings: { cachePath } })
  const worker = await mountWorker(main, { host })

  assert.equal((await worker.request('quotes.get')).state, 'missing')
  assert.equal(updates(host)[0].text, 'ticker: no data')
  assert.equal(updates(host)[0].tone, 'warning')

  await writeFile(cachePath, sampleCache(new Date()), 'utf8')
  assert.equal((await worker.request('quotes.get')).state, 'ok')
  assert.equal(updates(host).at(-1)?.visible, true)
  assert.equal(worker.posts.at(-1)?.event, 'quotes.changed')
  await worker.deactivate()
})

test('a cache the daemon stopped writing shows as stopped', async () => {
  await writeFile(cachePath, sampleCache(new Date(Date.now() - 3_600_000)), 'utf8')
  const host = mockHost({ settings: { cachePath } })
  const worker = await mountWorker(main, { host })

  assert.equal((await worker.request('quotes.get')).state, 'stale')
  assert.equal(updates(host)[0].text, 'ticker: daemon stopped')
  await worker.deactivate()
})

test('watchlist and daemon actions run the CLI with fixed arguments', async () => {
  await writeFile(cachePath, sampleCache(new Date()), 'utf8')
  // /bin/echo stands in for ticker-watch: its output is the arguments it was given.
  const host = mockHost({ settings: { cachePath, executable: '/bin/echo' } })
  const worker = await mountWorker(main, { host })

  assert.deepEqual(await worker.request('watchlist.add', { symbol: ' msft ' }), { ok: true, message: 'add msft' })
  assert.deepEqual(await worker.request('watchlist.remove', { symbol: '0700.HK' }), { ok: true, message: 'remove 0700.HK' })
  assert.deepEqual(await worker.request('daemon.start'), { ok: true, message: 'daemon start' })
  assert.equal(await worker.command('ticker-watch.startDaemon'), 'daemon start')
  await worker.deactivate()
})

test('text that is not a symbol never reaches the command line', async () => {
  const host = mockHost({ settings: { cachePath, executable: '/bin/echo' } })
  const worker = await mountWorker(main, { host })

  for (const symbol of ['--force', 'AAPL; touch /tmp/pwned', '$(id)']) {
    const result = await worker.request('watchlist.add', { symbol })
    assert.equal(result.ok, false)
    assert.match(result.message, /does not look like a symbol/)
  }
  await worker.deactivate()
})

test('a missing executable is explained', async () => {
  const host = mockHost({ settings: { cachePath, executable: 'ticker-watch-is-not-installed' } })
  const worker = await mountWorker(main, { host })

  const result = await worker.request('daemon.start')
  assert.equal(result.ok, false)
  assert.match(result.message, /Could not find "ticker-watch-is-not-installed"/)
  await worker.deactivate()
})
