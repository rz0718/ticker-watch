// A cache as the ticker-watch daemon writes it, for tests and `orca plugin check`.
// Prices are from the live feeds on 2026-12-17.
export function sampleCache(updatedAt: Date, refreshSeconds = 5): string {
  const stamp = updatedAt.toISOString()
  const quote = (fields: Record<string, unknown>) => ({
    currency: 'USD',
    market_state: 'OPEN',
    session: null,
    quote_time: stamp,
    updated_at: stamp,
    source: 'tencent',
    error: null,
    ...fields
  })
  return JSON.stringify({
    updated_at: stamp,
    refresh_seconds: refreshSeconds,
    source: 'tencent+yfinance',
    quotes: [
      quote({ symbol: 'XAUUSD', name: 'Gold Spot', type: 'commodity', price: 3675.54, previous_close: 3658, change: 17.54, change_percent: 0.4795 }),
      quote({ symbol: '^HSI', name: 'Hang Seng', type: 'index', currency: 'HKD', price: 21881.2, previous_close: 21956.81, change: -75.61, change_percent: -0.3444 }),
      quote({ symbol: 'NVDA', name: 'NVIDIA', type: 'us', price: 126.02, previous_close: 123.28, change: 2.74, change_percent: 2.2226, market_state: 'OVERNIGHT', session: 'overnight', source: 'yahoo-stream' }),
      quote({ symbol: 'AAPL', name: 'Apple', type: 'us', price: 326.57, previous_close: 327.68, change: -1.11, change_percent: -0.3387, market_state: 'CLOSED' }),
      quote({ symbol: '0700.HK', name: 'Tencent', type: 'hk', currency: 'HKD', price: 340.4, previous_close: 342.4, change: -2, change_percent: -0.5841 }),
      quote({ symbol: 'BTC-USD', name: 'Bitcoin', type: 'crypto', price: 44707.12, previous_close: 43982, change: 725.12, change_percent: 1.6487, source: 'yahoo-stream' }),
      quote({ symbol: 'NOPE', name: 'NOPE', type: 'us', currency: null, price: null, previous_close: null, change: null, change_percent: null, market_state: 'ERROR', quote_time: null, source: 'tencent+yfinance', error: 'No data returned' })
    ]
  })
}
