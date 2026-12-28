# Ticker Watch for Orca

Puts the `ticker-watch` quotes inside [Orca](https://github.com/stablyai/orca):

- **Status bar:** up to four quotes at a time, each coloured by direction, rotating through the watchlist. Pressing one toggles the right sidebar.
- **Sidebar panel:** the whole watchlist grouped by market. A header per market says whether it is open, on lunch break, in pre-market, after hours or overnight trading, or closed; a symbol only says so when it differs, and prices that cannot move are lighter. There is a button to start the daemon when prices are out of date, and an Edit mode to add and remove symbols.
- **Command palette:** `Ticker Watch: Start Daemon`.

The plugin fetches nothing itself. It reads the cache the `ticker-watch` daemon keeps fresh (`~/.cache/ticker-watch/latest.json`) once a second, so what Orca shows is what `ticker-watch status` shows. It works with a cache written by 0.1 as well as 0.2.

## Install

`ticker-watch` itself must be installed first (see the repository README).

```sh
orca plugin install /path/to/ticker-watch/orca-plugin
```

Orca refuses a plugin that runs code until you approve it, and prints what it would be granted together with the command to re-run with `--approve`. This plugin asks for:

- **Its own Node.js worker**, which is what reads the cache file and runs the `ticker-watch` command. It runs `ticker-watch daemon start`, `ticker-watch add <symbol>` and `ticker-watch remove <symbol>`, only when you press the matching button, never through a shell.
- **Its own settings**, nothing else: no workspace, terminal, agent or network access through Orca.

## Settings

Under Settings → Plugins → Ticker Watch:

| Setting | Default | |
| --- | --- | --- |
| Symbols in the status bar | 3 | 0 to 4; 0 hides the status bar items |
| Seconds per status bar page | 6 | how long each group stays before the next rotates in |
| Show names instead of codes | off | `Tencent` rather than `0700.HK` |
| ticker-watch executable | `ticker-watch` | set a full path if Orca cannot find it |
| Cache file | empty | empty means `~/.cache/ticker-watch/latest.json` |

Orca started from the Dock does not see your shell `PATH`, so the plugin also looks in `/opt/homebrew/bin`, `/usr/local/bin` and `~/.local/bin`.

## Develop

No build step: Orca loads the TypeScript as written.

```sh
orca plugin test .         # 28 tests: formatting, worker, panel
orca plugin check .        # renders the panel in each scenario of src/panel.check.ts
npx -p typescript tsc -p . # type-check
orca plugin dev watch .    # load into Orca, reload on save
```

- `src/quotes.ts` parses the cache and formats quotes; it mirrors `src/ticker_watch/render.py`.
- `src/worker.ts` reads the cache, updates the status bar items and answers the panel.
- `src/panel.tsx` is the sidebar panel.
- `src/protocol.ts` types the requests between the two.
