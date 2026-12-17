// `orca plugin check` renders the panel once per scenario, with the worker running on the same
// mock host. The worker reads a real file, so each scenario points it at a cache written here.
import { mkdtemp, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { defineCheck } from 'orca/testing'
import { sampleCache } from './sample'

const dir = await mkdtemp(join(tmpdir(), 'ticker-watch-check-'))
const live = join(dir, 'live.json')
const stopped = join(dir, 'stopped.json')
await writeFile(live, sampleCache(new Date()), 'utf8')
await writeFile(stopped, sampleCache(new Date(Date.now() - 3_600_000)), 'utf8')

export default defineCheck({
  live: { settings: { cachePath: live } },
  dark: { settings: { cachePath: live }, theme: 'dark' },
  daemonStopped: { settings: { cachePath: stopped } },
  noCache: { settings: { cachePath: join(dir, 'missing.json') } }
})
