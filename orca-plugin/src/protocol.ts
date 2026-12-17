// The panel <-> worker contract, declared once: src/panel.tsx and src/worker.ts both read it.
import type { Snapshot } from './quotes'

/** What a daemon or watchlist action reports back. */
export type ActionResult = { ok: boolean; message: string }

declare module 'orca' {
  interface PluginRequests {
    /** The quotes the worker last read from the daemon's cache. */
    'quotes.get': { output: Snapshot }
    /** Runs `ticker-watch daemon start`. */
    'daemon.start': { output: ActionResult }
    /** Runs `ticker-watch add <symbol>`. */
    'watchlist.add': { input: { symbol: string }; output: ActionResult }
    /** Runs `ticker-watch remove <symbol>`. */
    'watchlist.remove': { input: { symbol: string }; output: ActionResult }
  }
  interface PluginPanelEvents {
    /** Posted whenever the cache changes or goes stale. */
    'quotes.changed': Snapshot
  }
}
