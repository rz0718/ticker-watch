# ticker-watch

`ticker-watch` is a small read-only terminal quote monitor for US, Hong Kong and Japanese stocks, gold and crypto.

It keeps a compact price line visible while you work: in tmux, in the Claude Code status line, or as a live table in a spare pane. A background daemon keeps a local cache fresh every few seconds; everything on screen reads that cache.

![ticker-watch tmux marquee demo](assets/ticker-watch-tmux-demo.gif)

## Install

Python 3.10 or newer.

```bash
uv tool install git+https://github.com/rz0718/ticker-watch
```

From a clone, for development:

```bash
pip install -e ".[dev]"
```

## Quick Start

```bash
ticker-watch init            # gold, S&P 500, NVDA, AAPL, TSLA, Hang Seng, Tencent, Alibaba, Meituan, BTC
ticker-watch daemon start
ticker-watch status
ticker-watch watch           # live table
```

```text
XAU 3,675.54 ▲0.5% | GSPC 6,974.08 ▲1.2% | NVDA 126.02 ▲2.2% ovn | HSI 21,881 ▼0.3% | 0700.HK 340.40 ▼0.6% | BTC 44,707 ▲1.6%
```

`ovn`, `pre` and `post` mark a US price from the overnight, pre-market or post-market session; its change is measured from the regular close. Yahoo carries overnight trading for most large US stocks and ETFs but not all (SOXL and SOXS had none when checked): a symbol without it shows its post-market close, tagged `post`, until pre-market opens. `ticker-watch add` says which applies when you add a US symbol during the overnight session. A trailing `?` after a price means that symbol has not been confirmed for a while although the rest of the cache is updating.

## What Is Real-Time

| Asset class | Source | How fresh |
| --- | --- | --- |
| Hong Kong stocks and indices | Tencent quote feed, polled every `refresh_seconds` | Live. Yahoo is 15 minutes behind for Hong Kong. |
| Japanese stocks (`6525.T`) | Yahoo: one poll of its quote endpoint for all of them, every 10s | 15 to 20 minutes behind: neither free source has live Tokyo prices, and Tencent's were older than Yahoo's when checked. |
| Gold and silver spot (`XAUUSD`, `XAGUSD`), COMEX (`GC=F`, `SI=F`, `HG=F`, `CL=F`) | Tencent quote feed | Updates every few seconds. Yahoo has no spot gold and is 10 minutes behind on COMEX. |
| US stocks and ETFs | Yahoo only: the streaming socket, plus a poll of its quote endpoint every 10s | Regular session: the stream, tick by tick; the poll supplies the price before the first tick and for a symbol the stream is quiet on. After hours: the poll alone. It gives the overnight price where Yahoo has one, otherwise the last pre- or post-market price, so a symbol shows the same thing after a restart as before it. Tencent is only the fallback for a symbol Yahoo does not answer for. |
| US indices | Tencent quote feed | Polled every `refresh_seconds`. |
| Crypto | Coinbase's public websocket, for every coin Coinbase lists; Yahoo (its stream and a 10s poll of its quote endpoint) for the rest | Tick by tick, straight from the exchange. Yahoo also takes over a Coinbase coin if Coinbase goes silent for 30 seconds. Both measure the change from the price 24 hours earlier, so the percentage does not jump at a handover. |

The newest price wins, judged by the timestamp the source put on it. If a source fails, the last known price stays on screen. A symbol the Tencent feed does not carry falls back to Yahoo automatically.

These sources are public and need no key and no login. Tencent and Yahoo are not official market-data products, so treat their numbers as indicative.

### Longbridge (optional)

With a [Longbridge](https://open.longbridge.com/docs) account that has OpenAPI enabled, US stocks, Hong Kong stocks and the Hang Seng indices come from Longbridge instead, polled every `refresh_seconds` in every session. It has overnight prices for symbols Yahoo lacks, such as SOXL. The sources above take over for a symbol Longbridge does not answer for, and whenever it is unreachable. Japanese stocks, gold, crypto and US indices do not change.

```bash
pip install -e ".[longbridge]"
ticker-watch longbridge login     # approve in the browser; leave account and trading permissions off
ticker-watch daemon restart
ticker-watch longbridge status    # is the login working, and until when do the quote packages run
ticker-watch longbridge logout    # revoke the login and go back to the sources above
```

There are no API keys to store. The login is a token in `~/.longbridge/openapi/tokens/`, readable only by you and renewed automatically; it lapses after about a month without use. It is only used with `provider: auto`.

## Commands

```bash
ticker-watch init [--force]
ticker-watch once                      # print the table once (the daemon's cache if it is fresh)
ticker-watch watch                     # live table
ticker-watch status [options]          # one line, from the cache
ticker-watch add SYMBOL [SYMBOL...]    # --type, --name, --force
ticker-watch remove SYMBOL
ticker-watch preset [gold|us|hk|crypto|all]
ticker-watch list
ticker-watch config [--provider auto|yahoo|tencent] [--refresh N] [--stream/--no-stream] [--weekend-pause/--no-weekend-pause]
ticker-watch daemon start|stop|restart|status
ticker-watch daemon install|uninstall  # start at login (macOS)
```

## Symbols

Symbols follow Yahoo's spelling, with a few shortcuts:

```bash
ticker-watch add AAPL MSFT BRK-B       # US
ticker-watch add 700 9988.HK           # Hong Kong: 700, 0700.HK and 00700.HK are the same
ticker-watch add 6525.T 285A.T         # Tokyo: Yahoo's .T suffix
ticker-watch add 6525 --type jp        # the same; a bare number is otherwise a Hong Kong code
ticker-watch add GOLD SILVER GC=F      # spot gold (XAUUSD), spot silver (XAGUSD), COMEX gold
ticker-watch add BTC ETH-USD           # crypto
ticker-watch add HSI HSTECH SPX        # indices: ^HSI, ^HSTECH, ^GSPC, also ^IXIC, ^DJI, ^NDX, ^HSCEI
ticker-watch add 0700.HK --name Tencent
```

The type (`us`, `hk`, `jp`, `crypto`, `commodity`, `index`) is inferred from the symbol. Pass `--type` to override it; that also turns the shortcuts off, so `ticker-watch add GOLD --type us` adds the US-listed ticker instead of spot gold.

`add` looks each symbol up first and shows its name and price. A symbol no source has a price for is not added, so a typo does not end up on the watchlist; `--force` adds it anyway. If the sources cannot be reached, the symbol is added unchecked.

Presets add a ready-made group and leave symbols you already have alone:

```bash
ticker-watch preset            # show the groups
ticker-watch preset gold hk    # add two of them
```

## Config

`ticker-watch init` creates `~/.config/ticker-watch/config.yaml`:

```yaml
refresh_seconds: 5      # how often the cache is rewritten (minimum 1)
provider: auto          # auto | yahoo | tencent
stream: true            # overlay streaming ticks (Yahoo; Coinbase for crypto)
weekend_pause: true     # stop fetching each market while it is shut for the weekend
watchlist:
  - symbol: XAUUSD
    type: commodity
    name: Gold Spot
  - symbol: NVDA
    type: us
    name: NVIDIA
  - symbol: 0700.HK
    type: hk
    name: Tencent
```

- `provider: auto` uses the routing in the table above. `yahoo` uses only Yahoo (poll plus stream), crypto included. `tencent` uses only the Tencent feed, which is not wired up for crypto or Japanese stocks.
- Yahoo is never polled more often than every 30 seconds per symbol, whatever `refresh_seconds` says. The stream covers the gap. In `auto` mode, US stocks, Japanese stocks and crypto also get a poll of Yahoo's quote endpoint: one request for all symbols of a kind, every 10 seconds (or `refresh_seconds`, if that is longer), in every session.
- The daemon re-reads the config every cycle, so `add`, `remove`, `preset` and `config` take effect without a restart.

### Weekend pause

The daemon stops asking for a symbol while its market is shut for the weekend. Each market follows its own clock, daylight saving included:

| Market | Paused from | Until |
| --- | --- | --- |
| US stocks and indices | Friday 20:05 New York, after post-market | Sunday 20:00 New York, when overnight trading starts |
| Hong Kong | Friday 16:15 Hong Kong | Monday 09:00 Hong Kong |
| Japan | Friday 16:00 Tokyo | Monday 09:00 Tokyo |
| Gold and commodities | Friday 17:05 New York | Sunday 17:00 New York |
| Crypto | never | |

The last price stays on screen, marked `PAUSED` in the table. A symbol without a price from after the close (just added, or the laptop was asleep at the time) is still fetched until it has one. `ticker-watch config --no-weekend-pause` turns this off. Exchange holidays are not covered, and `ticker-watch watch` without a daemon fetches everything.

A config written by 0.1 keeps working as it was (`provider: yahoo`, 60 seconds). To switch it to real-time:

```bash
ticker-watch config --provider auto --refresh 5
```

## Status Line

`ticker-watch status` prints one line from the cache and never touches the network. It takes about 0.1s, so calling it every second is fine.

```bash
ticker-watch status --max-symbols 4 --rotate         # 4 at a time, moving on every 5s
ticker-watch status --marquee --marquee-width 90     # scrolling tape
ticker-watch status --names                          # "Tencent" instead of "0700.HK"
ticker-watch status --format ansi                    # coloured for a terminal
ticker-watch status --format tmux                    # coloured for tmux
ticker-watch status --format hud                     # {"label": "..."} for claude-hud
ticker-watch status --format json                    # the whole cache
ticker-watch status --max-symbols 4 --rotate --rotate-seconds 10   # slower rotation
ticker-watch status --marquee --marquee-step 2       # faster scrolling
```

If the cache is older than it should be (2.5 × `refresh_seconds`, at least 30 seconds: usually the daemon stopped), the line starts with `STALE`. `--no-show-stale` hides that.

### tmux

```bash
set -g status-right "#(ticker-watch status --format tmux --marquee --marquee-width 90)"
set -g status-right-length 200
set -g status-interval 1
```

If tmux does not show prices, use the absolute path, because the tmux server may not share your shell `PATH`:

```bash
set -g status-right "#(/opt/homebrew/bin/ticker-watch status --format tmux --marquee --marquee-width 90)"
```

### Claude Code

Claude Code's status line is a shell command, so the ticker can sit in it whatever terminal you use. In `~/.claude/settings.json`:

```json
{
  "statusLine": {
    "type": "command",
    "command": "ticker-watch status --format ansi --max-symbols 6 --rotate",
    "refreshInterval": 5
  }
}
```

`refreshInterval` (seconds) makes Claude Code re-run the command while the session is idle; without it the line only updates when something happens in the conversation.

To keep an existing status line and put the ticker on its own line underneath, append it to the command you already have:

```text
<your current command>; ticker-watch status --format ansi --max-symbols 6 --rotate
```

With [claude-hud](https://github.com/jarrodwatts/claude-hud) there is also a built-in slot. It holds 50 characters, so show two symbols at a time:

```text
... node "${plugin_dir}dist/index.js" --extra-cmd "ticker-watch status --format hud --max-symbols 2 --rotate"
```

### Orca

`orca-plugin/` is a plugin for [Orca](https://github.com/stablyai/orca). It shows the quotes in Orca's own status bar, coloured by direction and rotating through the watchlist, and adds a sidebar panel with the full list. It reads the same cache, so the daemon must be running.

```bash
orca plugin install /path/to/ticker-watch/orca-plugin
```

Orca asks you to approve it first, because the plugin runs its own worker (to read the cache file and to run `ticker-watch daemon start`, `add` and `remove` when you press those buttons). See [orca-plugin/README.md](orca-plugin/README.md).

### Any terminal

Run `ticker-watch watch` in a split pane. When the daemon is running it only redraws the daemon's cache, so several panes cost nothing extra.

## Daemon

```bash
ticker-watch daemon start
ticker-watch daemon status
ticker-watch daemon restart
ticker-watch daemon stop
```

On macOS, `ticker-watch daemon install` makes the daemon start at every login and come back if it dies, through a LaunchAgent (`~/Library/LaunchAgents/com.ticker-watch.daemon.plist`). `daemon stop` then stops it until `daemon start` or the next login, and `daemon uninstall` undoes the install and leaves the daemon running. Run `install` again if you move ticker-watch to another Python.

The foreground loop is `ticker-watch daemon run`. The log is `~/.cache/ticker-watch/ticker-watch.log`; it records source changes and errors, not every refresh, and rotates at 512 KB.

## Files

- Config: `~/.config/ticker-watch/config.yaml`
- Cache: `~/.cache/ticker-watch/latest.json`
- Daemon log: `~/.cache/ticker-watch/ticker-watch.log`

`TICKER_WATCH_CONFIG_DIR` and `TICKER_WATCH_CACHE_DIR` override the two directories.

## Development

```bash
pip install -e ".[dev]"
pytest                          # Yahoo's quote endpoint and Coinbase are stubbed out
```

The Orca plugin has its own tests and checks; see [orca-plugin/README.md](orca-plugin/README.md#develop).

## Safety

Read-only: no orders, and no account data. No login or key is needed; the optional Longbridge login is used for quotes only. It makes plain HTTPS requests to Yahoo Finance (through `yfinance`) and to Tencent's public quote endpoint (`qt.gtimg.cn`), and, when `stream` is on, opens one WebSocket to Yahoo's streamer and, for crypto in `auto` mode, one to Coinbase's public feed (`ws-feed.exchange.coinbase.com`).

## License

MIT
