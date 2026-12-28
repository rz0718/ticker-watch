import { assert, test } from 'orca/testing'
import {
  formatPrice,
  grouped,
  isClosed,
  isLagging,
  isValidSymbol,
  ownStatus,
  parseCache,
  statusSlots,
  type Snapshot,
  type Status
} from './quotes'
import { sampleCache } from './sample'

const NOW = Date.parse('2026-12-17T03:05:10Z')
const fresh = (): Snapshot => parseCache(sampleCache(new Date(NOW - 2000)), NOW)
const slots = (snapshot: Snapshot, nowMs = NOW, count = 3, showNames = false) =>
  statusSlots(snapshot, { count, rotateSeconds: 6, showNames, nowMs })

test('parses the cache the daemon writes', () => {
  const snapshot = fresh()
  assert.equal(snapshot.state, 'ok')
  assert.equal(snapshot.source, 'tencent+yfinance')
  assert.equal(snapshot.quotes.length, 7)
  const nvda = snapshot.quotes[2]
  assert.equal(nvda.changePercent, 2.2226)
  assert.equal(nvda.session, 'overnight')
  assert.equal(nvda.quoteTime, NOW - 2000)
})

test('a cache written by 0.1 has no session or quote time', () => {
  const old = JSON.stringify({
    updated_at: '2026-12-17T03:05:08+00:00',
    refresh_seconds: 60,
    source: 'yfinance',
    quotes: [{ symbol: 'NVDA', name: 'NVIDIA', type: 'us', price: 123.28, change_percent: 3.41, updated_at: '2026-12-17T03:05:08+00:00' }]
  })
  const snapshot = parseCache(old, NOW)
  assert.equal(snapshot.state, 'ok')
  assert.equal(snapshot.quotes[0].session, null)
  assert.equal(snapshot.quotes[0].quoteTime, null)
  assert.equal(slots(snapshot)[0]?.text, 'NVDA 123.28 ▲3.4%')
})

test('timestamps without an offset are read as UTC', () => {
  const naive = sampleCache(new Date(NOW - 2000)).replaceAll('Z"', '"')
  assert.equal(parseCache(naive, NOW).updatedAt, NOW - 2000)
})

test('garbage is reported, not thrown', () => {
  assert.equal(parseCache('{truncated', NOW).state, 'unreadable')
  assert.equal(parseCache('[]', NOW).state, 'unreadable')
  assert.equal(parseCache('{"updated_at":"nope","quotes":[]}', NOW).state, 'unreadable')
})

test('a quote paused for the weekend is not lagging', () => {
  const cache = JSON.parse(sampleCache(new Date(NOW)))
  cache.quotes[0].updated_at = new Date(NOW - 3_600_000).toISOString()
  const lagging = () => {
    const snapshot = parseCache(JSON.stringify(cache), NOW)
    return isLagging(snapshot.quotes[0]!, snapshot)
  }
  assert.equal(lagging(), true)
  cache.quotes[0].paused = true
  assert.equal(lagging(), false)
})

test('a cache the daemon stopped rewriting is stale', () => {
  // refresh 5s: stale after max(12.5s, 30s)
  assert.equal(parseCache(sampleCache(new Date(NOW - 29_000)), NOW).state, 'ok')
  assert.equal(parseCache(sampleCache(new Date(NOW - 31_000)), NOW).state, 'stale')
  // refresh 60s: stale after 150s
  assert.equal(parseCache(sampleCache(new Date(NOW - 149_000), 60), NOW).state, 'ok')
  assert.equal(parseCache(sampleCache(new Date(NOW - 151_000), 60), NOW).state, 'stale')
})

test('formats prices like the CLI', () => {
  assert.equal(formatPrice(3675.54), '3,675.54')
  assert.equal(formatPrice(21881.2), '21,881')
  assert.equal(formatPrice(340.4), '340.40')
  assert.equal(formatPrice(0.345), '0.345')
  assert.equal(formatPrice(0.00001234), '0.00001234')
  assert.equal(formatPrice(null), '-')
})

test('status bar items show one page of quotes with a tone each', () => {
  const page = slots(fresh(), 0)
  assert.deepEqual(
    page.map((slot) => [slot?.text, slot?.tone]),
    [
      ['XAU 3,675.54 ▲0.5%', 'success'],
      ['HSI 21,881 ▼0.3%', 'danger'],
      ['NVDA 126.02 ▲2.2% ovn', 'success']
    ]
  )
  assert.equal(page[0]?.tooltip, 'Gold Spot (XAUUSD) · 3,675.54 USD +17.54 · OPEN via tencent')
})

test('status bar pages rotate and the last page is padded with hidden items', () => {
  const snapshot = fresh()
  const second = slots(snapshot, 6000)
  const third = slots(snapshot, 12_000)
  assert.deepEqual(second.map((slot) => slot?.text), ['AAPL 326.57 ▼0.3%', '0700.HK 340.40 ▼0.6%', 'BTC 44,707 ▲1.6%'])
  assert.deepEqual(third.map((slot) => slot?.text ?? null), ['NOPE ERR', null, null])
  assert.equal(third[0]?.tone, 'warning')
  // 7 quotes in pages of 3: the fourth period is the first page again.
  assert.equal(slots(snapshot, 18_000)[0]?.text, 'XAU 3,675.54 ▲0.5%')
})

test('status bar can show names and can be turned off', () => {
  assert.equal(slots(fresh(), 6000, 3, true)[1]?.text, 'Tencent 340.40 ▼0.6%')
  assert.deepEqual(slots(fresh(), 0, 0), [])
})

test('status bar says so when there is nothing trustworthy to show', () => {
  const stale = slots(parseCache(sampleCache(new Date(NOW - 600_000)), NOW))
  assert.deepEqual(stale.map((slot) => slot?.text ?? null), ['ticker: daemon stopped', null, null])
  assert.equal(stale[0]?.tone, 'warning')
  assert.equal(slots(parseCache('{', NOW))[0]?.text, 'ticker: no data')
})

test('a quote that stopped updating gets a question mark', () => {
  const snapshot = fresh()
  snapshot.quotes[0].updatedAt = snapshot.updatedAt - 91_000
  assert.equal(slots(snapshot, 0)[0]?.text, 'XAU 3,675.54? ▲0.5%')
})

test('groups quotes by market in a fixed order, indices included', () => {
  assert.deepEqual(
    grouped(fresh()).map((group) => [group.title, group.quotes.map((quote) => quote.symbol)]),
    [
      ['Gold and commodities', ['XAUUSD']],
      ['US', ['NVDA', 'AAPL', 'NOPE']],
      ['Hong Kong', ['^HSI', '0700.HK']],
      ['Crypto', ['BTC-USD']]
    ]
  )
})

test('Japanese stocks get their own group after Hong Kong', () => {
  const snapshot = fresh()
  snapshot.quotes.push({ ...snapshot.quotes[4], symbol: '6525.T', type: 'jp' })
  assert.deepEqual(
    grouped(snapshot).map((group) => group.title),
    ['Gold and commodities', 'US', 'Hong Kong', 'Japan', 'Crypto']
  )
})

/** The US group's status, and what each of its rows adds, for `[marketState, session]` pairs. */
function usStatuses(...rows: [string, string | null][]): [Status | null, string[]] {
  const snapshot = fresh()
  const nvda = snapshot.quotes[2]!
  snapshot.quotes = rows.map(([marketState, session]) => ({ ...nvda, marketState, session }))
  const us = grouped(snapshot)[0]!
  return [us.status, us.quotes.map((quote) => ownStatus(quote, us.status))]
}

test('a market says its status once and rows only say what differs', () => {
  assert.deepEqual(usStatuses(['POST', 'post'], ['POST', 'post']), ['After hours', ['', '']])
  assert.deepEqual(usStatuses(['OPEN', null], ['OPEN', null]), ['Open', ['', '']])
  // The weekend: the last price is a post-market one, but the market is closed.
  assert.deepEqual(usStatuses(['CLOSED', 'post'], ['CLOSED', null]), ['Closed', ['', '']])
  // Overnight trading that most of the watchlist has no prices for.
  assert.deepEqual(
    usStatuses(['CLOSED', 'post'], ['CLOSED', 'post'], ['OVERNIGHT', 'overnight']),
    ['Overnight', ['Closed', 'Closed', '']]
  )
  // One symbol has not traded in pre-market yet.
  assert.deepEqual(usStatuses(['PRE', 'pre'], ['PRE', null], ['PRE', 'pre']), ['Pre-market', ['', 'Regular', '']])
  // Nor has this one, and its last price is from after hours.
  assert.deepEqual(usStatuses(['PRE', 'pre'], ['PRE', 'post']), ['Pre-market', ['', 'After hours']])
  // An index has no pre-market price, but its market is in pre-market all the same.
  assert.deepEqual(usStatuses(['PRE', null]), ['Pre-market', ['Regular']])
  assert.deepEqual(usStatuses(['LUNCH', null], ['LUNCH', null]), ['Lunch break', ['', '']])
  assert.deepEqual(usStatuses(['REGULAR', null], ['POSTPOST', null]), ['Open', ['', 'Closed']])
  assert.deepEqual(usStatuses(['SOMETHING', null]), [null, ['']])
})

test('a symbol without data does not decide the status of its market', () => {
  const snapshot = fresh()
  snapshot.quotes = [snapshot.quotes[6]!, snapshot.quotes[3]!]
  const us = grouped(snapshot)[0]!
  assert.equal(us.status, 'Closed')
  assert.equal(ownStatus(us.quotes[0]!, us.status), '')
  assert.deepEqual(us.quotes.map(isClosed), [false, true])
})

test('symbols are checked before they reach the command line', () => {
  for (const good of ['AAPL', '700', '0700.HK', '6525.T', 'BTC-USD', '^HSI', 'GC=F', 'BRK-B', ' gold ']) {
    assert.equal(isValidSymbol(good), true, good)
  }
  for (const bad of ['', '--force', 'AAPL; rm -rf ~', '$(id)', 'A'.repeat(21), '-rf']) {
    assert.equal(isValidSymbol(bad), false, bad)
  }
})
