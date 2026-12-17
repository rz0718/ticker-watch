// The few Node APIs the worker and its tests use, so `npx tsc -p .` passes without @types/node.
declare module 'node:fs/promises' {
  export function readFile(path: string, encoding: 'utf8'): Promise<string>
  export function writeFile(path: string, data: string, encoding: 'utf8'): Promise<void>
  export function access(path: string, mode?: number): Promise<void>
  export function mkdtemp(prefix: string): Promise<string>
  export function rm(path: string, options: { recursive: boolean; force: boolean }): Promise<void>
}
declare module 'node:fs' {
  export const constants: { X_OK: number }
}
declare module 'node:child_process' {
  export function execFile(
    file: string,
    args: readonly string[],
    options: { timeout: number; maxBuffer: number },
    callback: (error: (Error & { code?: number | string }) | null, stdout: string, stderr: string) => void
  ): void
}
declare module 'node:os' {
  export function homedir(): string
  export function tmpdir(): string
}
declare module 'node:path' {
  export function join(...parts: string[]): string
  export function isAbsolute(path: string): boolean
  export const delimiter: string
}
declare const process: { env: Record<string, string | undefined> }
