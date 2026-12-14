// @vitest-environment node
import { spawnSync } from 'node:child_process'
import {
  cpSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  realpathSync,
  rmSync,
  symlinkSync,
  writeFileSync,
} from 'node:fs'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { afterEach, beforeEach, expect, it } from 'vitest'

const frontend = fileURLToPath(new URL('../', import.meta.url))
const relative = '.agents/skills/verify-moldy/scripts'
let root
let run
let scripts

beforeEach(() => {
  root = realpathSync(mkdtempSync(path.join(tmpdir(), 'verify-moldy-test-')))
  const git = spawnSync('git', ['init', '-q'], { cwd: root })
  expect(git.status).toBe(0)
  scripts = path.join(root, relative)
  cpSync(path.join(frontend, '..', relative), scripts, { recursive: true })
  symlinkSync(frontend, path.join(root, 'frontend'))
  run = path.join(root, '.verify-moldy/runs/partial')
  mkdirSync(run, { recursive: true })
  writeFileSync(path.join(run, 'state.env'), `RUN_ID=partial\nRUN_DIR="${run}"\n`)
})

afterEach(() => rmSync(root, { recursive: true, force: true }))

function cleanup(extra, env = {}) {
  writeFileSync(path.join(run, 'state.env'), extra, { flag: 'a' })
  return spawnSync(
    'bash',
    [
      '-c',
      `
    kill() { echo "$*" >> "$LOG"; [[ "$1" == -0 && ! -f "$LOG.sent" ]] || touch "$LOG.sent"; [[ ! -f "$LOG.sent" ]]; }
    ps() { echo "98765432 actual"; }
    lsof() { echo "n$CWD_PROBE"; }
    sleep() { :; }
    source "$1" partial
  `,
      'test',
      path.join(scripts, 'down.sh'),
    ],
    {
      encoding: 'utf8',
      env: { PATH: process.env.PATH, LOG: path.join(root, 'signals'), ...env },
    },
  )
}

it('never signals an inherited group during partial startup cleanup', () => {
  const result = cleanup('', { BACKEND_PGID: '98765432' })
  expect(result.status).toBe(0)
  expect(result.stdout).not.toContain('stopped backend')
})

it.each([
  ['stale', 'current'],
  ['actual', 'other'],
])('refuses a group with start time %s and working directory %s', (started, dir) => {
  const work = path.join(run, '.moldy-test-run.verify')
  const state = `WORK="${work}"\nFRONTEND_PGID=98765432\nFRONTEND_STARTED=${started}\n`
  const result = cleanup(state, { CWD_PROBE: dir === 'current' ? work : root })
  expect(result.status).not.toBe(0)
  expect(readFileSync(path.join(root, 'signals'), 'utf8')).not.toMatch(/TERM|KILL/)
  expect(result.stderr).toContain('cannot verify FRONTEND')
})

it('does not send KILL after an owned group has stopped', () => {
  const work = path.join(run, '.moldy-test-run.verify')
  const state = `WORK="${work}"\nFRONTEND_PGID=98765432\nFRONTEND_STARTED=actual\n`
  const result = cleanup(state, { CWD_PROBE: path.join(work, 'frontend') })
  expect(result.status).toBe(0)
  const signals = readFileSync(path.join(root, 'signals'), 'utf8')
  expect(signals).toContain('-TERM -- -98765432')
  expect(signals).not.toContain('KILL')
})

it('uses the selected run and never falls through to current for a missing ID', () => {
  symlinkSync('runs/partial', path.join(root, '.verify-moldy/current'))
  function drive(args) {
    return spawnSync(process.execPath, [path.join(scripts, 'drive.mjs'), 'auth-login', ...args], {
      env: { PATH: process.env.PATH, VERIFY_RUN_ID: 'requested' },
      encoding: 'utf8',
    }).stderr
  }
  expect(drive([])).toContain('/runs/requested/state.env')
  expect(drive(['--run', 'explicit'])).toContain('/runs/explicit/state.env')
  expect(drive(['--run'])).toContain('Invalid run ID')
})

it('does not issue login requests during a health check', () => {
  writeFileSync(
    path.join(run, 'state.env'),
    `
PG_DATA="${run}/pg" PG_BIN="${root}" PG_PORT=1 GIT_REV=dummy
WORKER_PGID=1 RUN_WORKER_PGID=1 PROXY_PGID=1 BACKEND_PGID=1 FRONTEND_PGID=1
BACKEND_PORT=1 FRONTEND_PORT=1 PROXY_PORT=1
WORK="${run}/.moldy-test-run.verify" USER_EMAIL=dummy USER_PASSWORD=dummy
APP_URL=https://local API_URL=https://local
`,
    { flag: 'a' },
  )
  const result = spawnSync(
    'bash',
    [
      '-c',
      `
    curl() { printf '%s\\n' "$*" >> "$LOG"; }
    source "$1" partial
  `,
      'test',
      path.join(scripts, 'doctor.sh'),
    ],
    {
      env: { PATH: process.env.PATH, LOG: path.join(root, 'requests') },
    },
  )
  expect(result.status).not.toBe(0)
  const calls = readFileSync(path.join(root, 'requests'), 'utf8')
  expect(calls).toContain('/api/health')
  expect(calls).not.toContain('/api/auth/login')
})
