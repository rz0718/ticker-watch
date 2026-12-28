// Pure helpers shared by the worker and the panel: no Node, no Orca imports.
// The formatting mirrors src/ticker_watch/render.py so the status bar, the panel and
// `ticker-watch status` read the same.

export type Quote = {
  symbol: string
  name: string
  type: string
  currency: string | null
  price: number | null
  change: number | null
  changePercent: number | null
  marketState: string | null
  session: string | null
  /** When the exchange stamped the price, in epoch ms; null when unknown. */
  quoteTime: number | null
  /** When the daemon last confirmed it, in epoch ms. */
  updatedAt: number
  source: string
  error: string | null
  /** True while its market is shut for the weekend and the daemon does not ask for it. */
  paused: boolean
}

export type SnapshotState = 'ok' | 'stale' | 'missing' | 'unreadable'

export type Snapshot = {
  state: SnapshotState
  /** When the daemon last wrote the cache, in epoch ms; 0 when there is no cache. */
  updatedAt: number
  refreshSeconds: number
  source: string
  quotes: Quote[]
}

export type Tone = 'neutral' | 'success' | 'warning' | 'danger'

export type Slot = { text: string; tone: Tone; tooltip: string }

export const EMPTY: Snapshot = {
  state: 'missing',
  updatedAt: 0,
  refreshSeconds: 5,
  source: '',
  quotes: []
}

const MIN_STALE_MS = 30_000
const LAG_MIN_MS = 90_000
const SESSION_TAGS: Record<string, string> = { pre: 'pre', post: 'post', overnight: 'ovn' }
const LABELS: Record<string, string> = { XAUUSD: 'XAU', XAGUSD: 'XAG' }

const MARKET_TITLES: Record<string, string> = {
  commodity: 'Gold and commodities',
  us: 'US',
  hk: 'Hong Kong',
  jp: 'Japan',
  crypto: 'Crypto'
}
const MARKET_ORDER = ['commodity', 'us', 'hk', 'jp', 'crypto']

function time(value: unknown): number | null {
  if (typeof value !== 'string') return null
  // The daemon writes ISO timestamps; ones without an offset are UTC.
  const ms = Date.parse(/[zZ]|[+-]\d\d:?\d\d$/.test(value) ? value : `${value}Z`)
  return Number.isNaN(ms) ? null : ms
}

function num(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null
}

function str(value: unknown): string | null {
  return typeof value === 'string' && value.trim() ? value : null
}

/** Reads the daemon's latest.json. Fields a 0.1 cache lacks (session, quote_time) become null. */
export function parseCache(text: string, nowMs: number): Snapshot {
  let data: unknown
  try {
    data = JSON.parse(text)
  } catch {
    return { ...EMPTY, state: 'unreadable' }
  }
  if (typeof data !== 'object' || data === null) return { ...EMPTY, state: 'unreadable' }
  const cache = data as Record<string, unknown>
  const updatedAt = time(cache.updated_at)
  if (updatedAt === null || !Array.isArray(cache.quotes)) return { ...EMPTY, state: 'unreadable' }

  const refreshSeconds = num(cache.refresh_seconds) ?? 60
  const quotes: Quote[] = []
  for (const row of cache.quotes) {
    if (typeof row !== 'object' || row === null) continue
    const item = row as Record<string, unknown>
    const symbol = str(item.symbol)
    if (!symbol) continue
    quotes.push({
      symbol,
      name: str(item.name) ?? symbol,
      type: str(item.type) ?? 'us',
      currency: str(item.currency),
      price: num(item.price),
      change: num(item.change),
      changePercent: num(item.change_percent),
      marketState: str(item.market_state),
      session: str(item.session),
      quoteTime: time(item.quote_time),
      updatedAt: time(item.updated_at) ?? updatedAt,
      source: str(item.source) ?? '',
      error: str(item.error),
      paused: item.paused === true
    })
  }
  const snapshot: Snapshot = {
    state: 'ok',
    updatedAt,
    refreshSeconds,
    source: str(cache.source) ?? '',
    quotes
  }
  return isStale(snapshot, nowMs) ? { ...snapshot, state: 'stale' } : snapshot
}

/** True when the daemon has stopped rewriting the cache. */
export function isStale(snapshot: Snapshot, nowMs: number): boolean {
  if (snapshot.updatedAt === 0) return false
  return nowMs - snapshot.updatedAt > Math.max(snapshot.refreshSeconds * 2500, MIN_STALE_MS)
}

/** True when one symbol stopped updating while the rest of the cache moves on. */
export function isLagging(quote: Quote, snapshot: Snapshot): boolean {
  if (quote.error || quote.paused) return false
  return snapshot.updatedAt - quote.updatedAt > Math.max(LAG_MIN_MS, snapshot.refreshSeconds * 6000)
}

export function formatPrice(value: number | null): string {
  if (value === null) return '-'
  const magnitude = Math.abs(value)
  if (magnitude >= 10000) return value.toLocaleString('en-US', { maximumFractionDigits: 0 })
  if (magnitude >= 1 || magnitude === 0) {
    return value.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
  }
  if (magnitude >= 0.01) return value.toFixed(3)
  return value.toPrecision(4)
}

export function formatChange(quote: Quote): string {
  if (quote.changePercent === null) return '-'
  const arrow = quote.changePercent > 0 ? '▲' : quote.changePercent < 0 ? '▼' : '→'
  return `${arrow}${Math.abs(quote.changePercent).toFixed(1)}%`
}

export function compactLabel(quote: Quote): string {
  const { symbol, type } = quote
  if (LABELS[symbol]) return LABELS[symbol]
  if (type === 'crypto' && symbol.endsWith('-USD')) return symbol.slice(0, -4)
  if (type === 'index' && symbol.startsWith('^')) return symbol.slice(1)
  if (type === 'commodity' && symbol.endsWith('=F')) return symbol.slice(0, -2)
  return symbol
}

export function sessionTag(quote: Quote): string {
  return SESSION_TAGS[quote.session ?? ''] ?? ''
}

/** The market whose hours a quote follows; mirrors market_of in src/ticker_watch/symbols.py. */
function marketOf(quote: Quote): string {
  if (quote.type !== 'index') return quote.type
  return quote.symbol.startsWith('^HS') ? 'hk' : 'us'
}

export type Status = 'Open' | 'Lunch break' | 'Pre-market' | 'After hours' | 'Overnight' | 'Closed'

const STATUSES: Record<string, Status> = {
  OPEN: 'Open',
  LUNCH: 'Lunch break',
  PRE: 'Pre-market',
  POST: 'After hours',
  OVERNIGHT: 'Overnight',
  CLOSED: 'Closed',
  // Yahoo's own words, when it is the only source.
  REGULAR: 'Open',
  PREPRE: 'Closed',
  POSTPOST: 'Closed'
}

function statusOf(quote: Quote): Status | null {
  return STATUSES[quote.marketState ?? ''] ?? null
}

/** What most of a market's quotes say. It is `Closed` only when all of them are; null when none say. */
function sharedStatus(quotes: Quote[]): Status | null {
  const statuses = quotes.flatMap((quote) => statusOf(quote) ?? [])
  const trading = statuses.filter((status) => status !== 'Closed')
  if (trading.length === 0) return statuses.length ? 'Closed' : null
  const count = (status: Status) => trading.filter((other) => other === status).length
  return trading.reduce((best, status) => (count(status) > count(best) ? status : best))
}

/** Which trading a row's price is from, said only when that is not what its market is doing now. */
export function ownStatus(quote: Quote, market: Status | null): string {
  const status = statusOf(quote)
  if (quote.error || status === null) return ''
  if (status === 'Closed') return market === 'Closed' ? '' : 'Closed'
  const session = STATUSES[(quote.session ?? '').toUpperCase()]
  if (session) return session === market ? '' : session
  // In pre-market, say, a symbol whose last price is still the regular close.
  return market === 'Open' || market === 'Lunch break' ? '' : 'Regular'
}

/** True when the price cannot move, because its market is closed or it does not trade in this session. */
export function isClosed(quote: Quote): boolean {
  return statusOf(quote) === 'Closed'
}

export function toneOf(quote: Quote): Tone {
  if (quote.error || quote.price === null) return 'warning'
  if (quote.changePercent === null || quote.changePercent === 0) return 'neutral'
  return quote.changePercent > 0 ? 'success' : 'danger'
}

/** One status bar item for one quote, e.g. `NVDA 126.02 ▲2.2% ovn`. */
export function quoteSlot(quote: Quote, snapshot: Snapshot, showNames: boolean): Slot {
  const label = showNames && quote.name !== quote.symbol ? quote.name : compactLabel(quote)
  if (quote.error || quote.price === null) {
    return { text: `${label} ERR`, tone: 'warning', tooltip: `${quote.name}: ${quote.error ?? 'no data'}` }
  }
  const lag = isLagging(quote, snapshot) ? '?' : ''
  const tag = sessionTag(quote)
  const text = `${label} ${formatPrice(quote.price)}${lag} ${formatChange(quote)}${tag ? ` ${tag}` : ''}`
  const change = quote.change === null ? '' : ` ${quote.change > 0 ? '+' : ''}${formatPrice(quote.change)}`
  const details = [
    `${quote.name} (${quote.symbol})`,
    `${formatPrice(quote.price)} ${quote.currency ?? ''}${change}`.trim(),
    [quote.marketState, quote.source].filter(Boolean).join(' via ')
  ]
  return { text, tone: toneOf(quote), tooltip: details.filter(Boolean).join(' · ') }
}

/**
 * What each of `count` status bar items shows at `nowMs`. The watchlist is paged: every
 * `rotateSeconds` the next `count` symbols rotate in. An item with no quote gets null.
 */
export function statusSlots(
  snapshot: Snapshot,
  options: { count: number; rotateSeconds: number; showNames: boolean; nowMs: number }
): (Slot | null)[] {
  const { count, rotateSeconds, showNames, nowMs } = options
  if (count <= 0) return []
  const rest: null[] = Array.from({ length: count - 1 }, () => null)
  if (snapshot.state === 'missing' || snapshot.state === 'unreadable') {
    const tooltip =
      snapshot.state === 'missing'
        ? 'No quotes yet. Run `ticker-watch daemon start`, or press to open the panel.'
        : 'The cache file could not be read. Run `ticker-watch once`.'
    return [{ text: 'ticker: no data', tone: 'warning', tooltip }, ...rest]
  }
  if (snapshot.state === 'stale') {
    return [
      {
        text: 'ticker: daemon stopped',
        tone: 'warning',
        tooltip: 'Prices are out of date. Run `ticker-watch daemon start`, or press to open the panel.'
      },
      ...rest
    ]
  }
  const quotes = snapshot.quotes
  if (quotes.length === 0) return [{ text: 'ticker: empty', tone: 'neutral', tooltip: 'The watchlist is empty.' }, ...rest]

  const pages = Math.ceil(quotes.length / count)
  const page = Math.floor(nowMs / (Math.max(1, rotateSeconds) * 1000)) % pages
  const slots: (Slot | null)[] = []
  for (let index = 0; index < count; index += 1) {
    const quote = quotes[page * count + index]
    slots.push(quote ? quoteSlot(quote, snapshot, showNames) : null)
  }
  return slots
}

export type MarketGroup = { market: string; title: string; status: Status | null; quotes: Quote[] }

/** Quotes grouped by market, in a fixed order, for the panel. Indices go with their market. */
export function grouped(snapshot: Snapshot): MarketGroup[] {
  const markets = new Set([...MARKET_ORDER, ...snapshot.quotes.map(marketOf)])
  return [...markets].flatMap((market) => {
    const quotes = snapshot.quotes.filter((quote) => marketOf(quote) === market)
    if (quotes.length === 0) return []
    return [{ market, title: MARKET_TITLES[market] ?? market, status: sharedStatus(quotes), quotes }]
  })
}

/** What `ticker-watch add` accepts: letters, digits and the punctuation real symbols use. */
export function isValidSymbol(symbol: string): boolean {
  return /^[A-Za-z0-9^][A-Za-z0-9.^=\-/]{0,19}$/.test(symbol.trim())
}
