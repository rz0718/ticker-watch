// No build step: Orca strips the types and compiles the JSX when the panel loads.
import {
  atom,
  Box,
  Button,
  Callout,
  EmptyState,
  Heading,
  IconButton,
  Input,
  List,
  ListItem,
  plugin,
  read,
  RelativeTime,
  Row,
  set,
  Spinner,
  Stack,
  Switch,
  Text,
  type PanelContext
} from 'orca'
import {
  compactLabel,
  formatChange,
  formatPrice,
  grouped,
  isClosed,
  isLagging,
  isValidSymbol,
  ownStatus,
  toneOf,
  type Quote,
  type Snapshot,
  type Status
} from './quotes'

/** What the worker last read from the daemon's cache; null until it answers. */
const snapshot = atom<Snapshot | null>(null)
const editing = atom('editing', false)
const draft = atom('draft', '')
/** The outcome of the last button press, shown until the next one. */
const notice = atom<{ ok: boolean; message: string } | null>(null)
const busy = atom(false)

/** Fits a change such as ▼12.3%, in pixels. */
const CHANGE_WIDTH = 60

async function run(action: () => Promise<{ ok: boolean; message: string }>): Promise<void> {
  if (read(busy)) return
  set(busy, true)
  try {
    set(notice, await action())
  } catch (error) {
    set(notice, { ok: false, message: error instanceof Error ? error.message : String(error) })
  } finally {
    set(busy, false)
  }
}

function startDaemon(): Promise<void> {
  return run(() => plugin.request('daemon.start'))
}

function addSymbol(): Promise<void> {
  const symbol = read(draft).trim()
  if (!isValidSymbol(symbol)) {
    set(notice, { ok: false, message: 'Type a symbol such as AAPL, 700, GOLD or BTC.' })
    return Promise.resolve()
  }
  return run(async () => {
    const result = await plugin.request('watchlist.add', { symbol })
    if (result.ok) set(draft, '')
    return result
  })
}

function removeSymbol(symbol: string): Promise<void> {
  return run(() => plugin.request('watchlist.remove', { symbol }))
}

/** Runs once before the first render; what it pushes to `subscriptions` ends with the panel. */
export function setup(ctx: PanelContext): void {
  ctx.subscriptions.push(plugin.on('quotes.changed', (next) => set(snapshot, next)))
  plugin
    .request('quotes.get')
    .then((next) => set(snapshot, next))
    .catch((error: unknown) =>
      set(notice, { ok: false, message: error instanceof Error ? error.message : String(error) })
    )
}

function MarketHeader(props: { title: string; status: Status | null }) {
  const { title, status } = props
  const closed = status === 'Closed' || status === 'Lunch break'
  return (
    // A current list row, for its grey: high-contrast themes draw every neutral Box background in
    // the panel's own colour.
    <List label={title}>
      <ListItem current>
        <Box direction="row" justify="between" align="center" gap="sm">
          <Box shrink minWidth={0}>
            <Text weight="semibold" truncate>
              {title}
            </Text>
          </Box>
          {status === null ? null : (
            <Box shrink={false}>
              <Text muted={closed} size="xs" weight="medium">
                {closed ? '○' : status === 'Open' ? '●' : '◐'} {status}
              </Text>
            </Box>
          )}
        </Box>
      </ListItem>
    </List>
  )
}

function QuoteRow(props: { quote: Quote; market: Status | null; data: Snapshot; edit: boolean }) {
  const { quote, market, data, edit } = props
  const failed = quote.error !== null || quote.price === null
  const own = ownStatus(quote, market)
  return (
    <Box direction="row" justify="between" align="center" gap="sm" paddingX="sm">
      {/* Only the name gives way (and truncates): the rest stays whole, on one line. */}
      <Box direction="row" gap="xs" align="center" grow shrink minWidth={0}>
        <Box shrink={false}>
          <Text weight="semibold">{compactLabel(quote)}</Text>
        </Box>
        {quote.name !== quote.symbol ? (
          <Box shrink minWidth={0}>
            <Text muted size="xs" truncate>
              {quote.name}
            </Text>
          </Box>
        ) : null}
        {own ? (
          <Box shrink={false}>
            <Text muted size="xs">
              · {own}
            </Text>
          </Box>
        ) : null}
      </Box>
      <Box direction="row" gap="xs" align="center" shrink={false}>
        {failed ? (
          <Text tone="warning" size="xs">
            no data
          </Text>
        ) : (
          <>
            {/* The weight tells them apart in themes whose muted text is as dark as the rest. */}
            <Text muted={isClosed(quote)} weight={isClosed(quote) ? 'regular' : 'medium'}>
              {formatPrice(quote.price)}
              {isLagging(quote, data) ? '?' : ''}
            </Text>
            {/* One width for every change, so the prices line up. */}
            <Box direction="row" justify="end" width={CHANGE_WIDTH}>
              <Text tone={toneOf(quote)}>{formatChange(quote)}</Text>
            </Box>
          </>
        )}
        {edit ? (
          <IconButton
            icon="delete"
            label={`Remove ${quote.symbol}`}
            variant="ghost"
            size="xs"
            disabled={read(busy)}
            onPress={() => removeSymbol(quote.symbol)}
          />
        ) : null}
      </Box>
    </Box>
  )
}

export default function Panel() {
  const data = read(snapshot)
  const edit = read(editing)
  const message = read(notice)

  if (data === null) {
    return message ? (
      <Callout tone="danger" title="Ticker Watch could not load">
        <Text>{message.message}</Text>
      </Callout>
    ) : (
      <Spinner label="Loading quotes" />
    )
  }

  const hasQuotes = data.quotes.length > 0
  return (
    <Stack gap="md">
      <Row justify="between" align="center">
        <Heading level={2}>Ticker Watch</Heading>
        <Switch label="Edit" checked={edit} onChange={(next) => set(editing, next)} />
      </Row>

      {data.state === 'missing' || data.state === 'unreadable' ? (
        <EmptyState
          icon="bar-chart-3"
          title={data.state === 'missing' ? 'No quotes yet' : 'The cache could not be read'}
          description="The ticker-watch daemon fetches prices in the background."
        >
          <Button icon="play" disabled={read(busy)} onPress={startDaemon}>
            Start daemon
          </Button>
        </EmptyState>
      ) : null}

      {data.state === 'stale' ? (
        <Callout tone="warning" title="Prices are out of date">
          <Stack gap="sm">
            <Text>
              The daemon last wrote <RelativeTime at={data.updatedAt} />.
            </Text>
            <Row>
              <Button icon="play" size="sm" disabled={read(busy)} onPress={startDaemon}>
                Start daemon
              </Button>
            </Row>
          </Stack>
        </Callout>
      ) : null}

      {message ? (
        <Callout tone={message.ok ? 'success' : 'danger'}>
          <Text>{message.message}</Text>
        </Callout>
      ) : null}

      {edit ? (
        <Row gap="xs" align="end">
          <Box grow>
            <Input
              label="Add a symbol"
              placeholder="AAPL, 700, GOLD, BTC"
              value={read(draft)}
              maxLength={20}
              onChange={(value) => set(draft, value)}
              onSubmit={addSymbol}
            />
          </Box>
          <Button icon="add" disabled={read(busy)} onPress={addSymbol}>
            Add
          </Button>
        </Row>
      ) : null}

      {hasQuotes
        ? grouped(data).map((group) => (
            <Stack gap="xs">
              <MarketHeader title={group.title} status={group.status} />
              {group.quotes.map((quote) => (
                <QuoteRow quote={quote} market={group.status} data={data} edit={edit} />
              ))}
            </Stack>
          ))
        : null}

      {hasQuotes ? (
        <Text muted size="xs">
          {data.source} · updated <RelativeTime at={data.updatedAt} />
        </Text>
      ) : null}
    </Stack>
  )
}
