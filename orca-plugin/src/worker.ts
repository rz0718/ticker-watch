// The plugin's worker. It never fetches prices itself: the ticker-watch daemon keeps
// ~/.cache/ticker-watch/latest.json fresh, and this reads that file once a second, moves the
// quotes into Orca's status bar and posts them to the open panel. Because the plugin has status
// bar items, Orca keeps this worker running for as long as the plugin is enabled.
import { execFile } from 'node:child_process'
import { constants } from 'node:fs'
import { access, readFile } from 'node:fs/promises'
import { homedir } from 'node:os'
import { delimiter, isAbsolute, join } from 'node:path'
import type { OrcaWorkerApi } from 'orca/worker'
import type { ActionResult } from './protocol'
import { EMPTY, isStale, isValidSymbol, parseCache, statusSlots, type Slot, type Snapshot } from './quotes'

const SLOT_IDS = ['quote-1', 'quote-2', 'quote-3', 'quote-4']
const TICK_MS = 1000
const COMMAND_TIMEOUT_MS = 20_000
// Orca is usually started from the Dock, whose PATH lacks the places pip and Homebrew install to.
const EXTRA_BIN_DIRS = ['/opt/homebrew/bin', '/usr/local/bin', join(homedir(), '.local', 'bin')]

type Settings = {
  statusBarSymbols: number
  rotateSeconds: number
  showNames: boolean
  executable: string
  cachePath: string
}

const DEFAULTS: Settings = {
  statusBarSymbols: 3,
  rotateSeconds: 6,
  showNames: false,
  executable: 'ticker-watch',
  cachePath: ''
}

let timer: ReturnType<typeof setInterval> | undefined

export function defaultCachePath(env: Record<string, string | undefined> = process.env): string {
  if (env.TICKER_WATCH_CACHE_DIR) return join(env.TICKER_WATCH_CACHE_DIR, 'latest.json')
  return join(env.XDG_CACHE_HOME || join(homedir(), '.cache'), 'ticker-watch', 'latest.json')
}

async function readSettings(orca: OrcaWorkerApi): Promise<Settings> {
  const stored = await orca.settings.get().catch(() => ({}) as Record<string, unknown>)
  const int = (key: 'statusBarSymbols' | 'rotateSeconds', min: number, max: number): number => {
    const value = stored[key]
    return typeof value === 'number' ? Math.min(max, Math.max(min, Math.round(value))) : DEFAULTS[key]
  }
  const text = (key: 'executable' | 'cachePath'): string => {
    const value = stored[key]
    return typeof value === 'string' && value.trim() ? value.trim() : DEFAULTS[key]
  }
  return {
    statusBarSymbols: int('statusBarSymbols', 0, SLOT_IDS.length),
    rotateSeconds: int('rotateSeconds', 2, 120),
    showNames: stored.showNames === true,
    executable: text('executable'),
    cachePath: text('cachePath')
  }
}

async function resolveExecutable(name: string): Promise<string | null> {
  if (isAbsolute(name)) return name
  const dirs = [...(process.env.PATH ?? '').split(delimiter), ...EXTRA_BIN_DIRS].filter(Boolean)
  for (const dir of dirs) {
    const candidate = join(dir, name)
    try {
      await access(candidate, constants.X_OK)
      return candidate
    } catch {
      // not here
    }
  }
  return null
}

/** Runs the ticker-watch CLI with fixed arguments: never through a shell. */
async function runCli(settings: Settings, args: string[]): Promise<ActionResult> {
  const executable = await resolveExecutable(settings.executable)
  if (!executable) {
    return {
      ok: false,
      message: `Could not find "${settings.executable}". Set its full path in Settings → Plugins → Ticker Watch.`
    }
  }
  return new Promise((resolve) => {
    execFile(executable, args, { timeout: COMMAND_TIMEOUT_MS, maxBuffer: 64 * 1024 }, (error, stdout, stderr) => {
      const output = `${stdout}\n${stderr}`.trim().split('\n').pop()?.trim() ?? ''
      resolve({ ok: !error, message: output || (error ? error.message : 'Done') })
    })
  })
}

export default async function activate(orca: OrcaWorkerApi): Promise<void> {
  let settings = await readSettings(orca)
  let snapshot: Snapshot = EMPTY
  let lastText: string | null = null
  let lastPosted = ''
  const shown: (string | null)[] = SLOT_IDS.map(() => null)

  async function load(): Promise<void> {
    const path = settings.cachePath || defaultCachePath()
    let text: string
    try {
      text = await readFile(path, 'utf8')
    } catch {
      snapshot = EMPTY
      lastText = null
      return
    }
    const now = Date.now()
    if (text !== lastText) {
      lastText = text
      snapshot = parseCache(text, now)
    } else if (snapshot.state === 'ok' && isStale(snapshot, now)) {
      // Same bytes, but the daemon has stopped rewriting them.
      snapshot = { ...snapshot, state: 'stale' }
    }
  }

  function paintStatusBar(): void {
    const slots = statusSlots(snapshot, {
      count: settings.statusBarSymbols,
      rotateSeconds: settings.rotateSeconds,
      showNames: settings.showNames,
      nowMs: Date.now()
    })
    SLOT_IDS.forEach((id, index) => {
      const slot: Slot | null = slots[index] ?? null
      const key = slot ? `${slot.tone}|${slot.text}|${slot.tooltip}` : ''
      // Only talk to Orca when an item actually changes.
      if (shown[index] === key) return
      shown[index] = key
      const update = slot
        ? { id, text: slot.text, tone: slot.tone, tooltip: slot.tooltip, visible: true }
        : { id, visible: false }
      orca.host.call('statusBar.update', update).catch((error: unknown) => {
        shown[index] = null
        orca.log(`statusBar.update failed: ${error instanceof Error ? error.message : String(error)}`)
      })
    })
  }

  function postIfChanged(): void {
    const key = `${snapshot.state}|${snapshot.updatedAt}|${snapshot.quotes.length}`
    if (key === lastPosted) return
    lastPosted = key
    orca.panels.post('quotes.changed', snapshot)
  }

  async function tick(): Promise<void> {
    await load()
    paintStatusBar()
    postIfChanged()
  }

  async function act(args: string[]): Promise<ActionResult> {
    const result = await runCli(settings, args)
    await tick()
    return result
  }

  orca.panels.handle('quotes.get', async () => {
    await tick()
    return snapshot
  })
  orca.panels.handle('daemon.start', () => act(['daemon', 'start']))
  orca.panels.handle('watchlist.add', ({ symbol }) =>
    isValidSymbol(symbol)
      ? act(['add', symbol.trim()])
      : { ok: false, message: `"${symbol}" does not look like a symbol.` }
  )
  orca.panels.handle('watchlist.remove', ({ symbol }) =>
    isValidSymbol(symbol)
      ? act(['remove', symbol.trim()])
      : { ok: false, message: `"${symbol}" does not look like a symbol.` }
  )
  orca.commands.register('ticker-watch.startDaemon', async () => (await act(['daemon', 'start'])).message)

  orca.settings.onDidChange(() => {
    void readSettings(orca).then((next) => {
      settings = next
      lastText = null
      void tick()
    })
  })

  await tick()
  timer = setInterval(() => void tick(), TICK_MS)
}

export function deactivate(): void {
  if (timer !== undefined) clearInterval(timer)
  timer = undefined
}
