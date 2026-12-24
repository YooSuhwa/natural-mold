// @vitest-environment node
import { spawnSync } from 'node:child_process'
import {
  cpSync,
  existsSync,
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
import { installDocumentSkill } from '../../.agents/skills/verify-moldy/scripts/document-skill.mjs'
import { checkEvidence } from '../../.agents/skills/verify-moldy/scripts/evidence.mjs'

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
  run = path.join(root, '.verify-moldy/runs/partial')
  mkdirSync(run, { recursive: true })
  writeFileSync(path.join(run, 'state.env'), `RUN_ID=partial\nRUN_DIR="${run}"\n`)
})

afterEach(() => rmSync(root, { recursive: true, force: true }))

it('retains expected console output but rejects a missing trace, page exception or HTTP 5xx', () => {
  const consolePath = path.join(run, 'console.jsonl')
  writeFileSync(consolePath, JSON.stringify({ type: 'error', text: '401 ()' }))
  expect(() => checkEvidence(run)).toThrow('missing trace.zip')
  writeFileSync(path.join(run, 'trace.zip'), 'trace')
  expect(() => checkEvidence(run)).not.toThrow()
  writeFileSync(consolePath, JSON.stringify({ type: 'pageerror' }))
  expect(() => checkEvidence(run)).toThrow('page exception')
  writeFileSync(consolePath, JSON.stringify({ type: 'http5xx', status: 503 }))
  expect(() => checkEvidence(run)).toThrow('HTTP 503')
})

function documentSkillApi(inspection) {
  const committed = []
  const intake = {
    id: 'intake',
    state: 'ready',
    report_digest: 'report',
    decision_digest: 'decision',
    allowed_actions: ['confirm_and_commit'],
    inspection,
  }
  const answers = {
    '/api/marketplace/items?resource_type=skill&source_kind=system_seed&limit=200': [
      { id: 'item', slug: 'docx-document' },
    ],
    '/api/marketplace/items/item': { latest_version: { id: 'version' } },
    '/api/skill-intakes/intake': intake,
  }
  const api = {
    get: async (url) => answers[url],
    post: async (url, body) => {
      if (!url.endsWith('/commit')) return { ...intake, state: 'inspecting' }
      committed.push(body)
      return { skill_id: 'skill' }
    },
  }
  return { api, committed }
}
const images = { SKILL_INSPECTOR_IMAGE: 'sha256:1', SKILL_SANDBOX_IMAGE: 'sha256:2' }

it('installs the document skill only with a complete inspection', async () => {
  const passed = documentSkillApi({ complete: true, missing_checks: [] })
  await expect(installDocumentSkill({ api: passed.api, expect, state: images })).resolves.toBe(
    'skill',
  )
  expect(passed.committed).toEqual([
    { report_digest: 'report', decision_digest: 'decision', confirmed: true },
  ])

  const failed = documentSkillApi({ complete: false, missing_checks: ['scanner_failed'] })
  await expect(installDocumentSkill({ api: failed.api, expect, state: images })).rejects.toThrow()
  expect(failed.committed).toEqual([])
})

it.each([
  ['SKILL_INSPECTOR_IMAGE', 'docker/skill-inspector/install.sh'],
  ['SKILL_SANDBOX_IMAGE', 'docker build --iidfile docker/skill-sandbox/e2e-image.id'],
])('says how to prepare a missing %s before it installs anything', async (name, command) => {
  const { api, committed } = documentSkillApi({ complete: true, missing_checks: [] })
  const install = installDocumentSkill({ api, expect, state: { ...images, [name]: '' } })
  await expect(install).rejects.toThrow(command)
  expect(committed).toEqual([])
})

it('uses a prepared skill image only while Docker still has it', () => {
  const pin = path.join(root, 'docker/skill-sandbox/e2e-image.id')
  const image = `sha256:${'a'.repeat(64)}`
  const read = (known) =>
    spawnSync(
      'bash',
      [
        '-c',
        `docker() { [[ "$3" == "$KNOWN" ]]; }; source "$1"; local_image skill-sandbox/e2e-image.id`,
        'test',
        path.join(scripts, 'lib.sh'),
      ],
      { encoding: 'utf8', env: { PATH: process.env.PATH, KNOWN: known } },
    )
  expect(read(image)).toMatchObject({ status: 0, stdout: '' })
  mkdirSync(path.dirname(pin), { recursive: true })
  writeFileSync(pin, `${image}\n`)
  expect(read(image)).toMatchObject({ status: 0, stdout: image })
  expect(read('removed')).toMatchObject({ status: 0, stdout: '' })
  writeFileSync(pin, 'moldy-skill-sandbox:local')
  expect(read('moldy-skill-sandbox:local')).toMatchObject({ status: 0, stdout: '' })
})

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
  expect(drive(['--run', '--headed', 'other'])).toContain('Invalid run ID')
  expect(drive(['--run=explicit'])).toContain('/runs/explicit/state.env')
  expect(drive(['--run=explicit', '--run', 'other'])).toContain('Invalid run ID')
  expect(drive(['--rum', 'explicit'])).toContain('usage:')
  expect(drive(['explicit'])).toContain('usage:')
})

it.each([[''], ['partial', 'other']])(
  'will not clean a run with ambiguous arguments %j',
  (...args) => {
    symlinkSync('runs/partial', path.join(root, '.verify-moldy/current'))
    const result = spawnSync('bash', [path.join(scripts, 'down.sh'), ...args], {
      env: { PATH: process.env.PATH },
    })
    expect(existsSync(path.join(run, 'CLEANED'))).toBe(false)
    expect(result.status).toBe(2)
  },
)

it('rejects a drive from a stale checkout before loading a journey', () => {
  const git = spawnSync(
    'git',
    [
      '-c',
      'user.name=Test',
      '-c',
      'user.email=test@example.com',
      'commit',
      '-q',
      '--allow-empty',
      '-m',
      'current',
    ],
    { cwd: root },
  )
  expect(git.status).toBe(0)
  const origin = 'https://verify-0123456789abcdef01234567.moldy.localhost:34567'
  writeFileSync(
    path.join(run, 'state.env'),
    `GIT_REV=stale\nWORK="${run}/.moldy-test-run.verify"\nAPP_URL=${origin}\nAPI_URL=${origin}\n`,
    { flag: 'a' },
  )
  const result = spawnSync(
    process.execPath,
    [path.join(scripts, 'drive.mjs'), 'missing', '--run', 'partial'],
    { encoding: 'utf8', env: { PATH: process.env.PATH } },
  )
  expect(result.status).not.toBe(0)
  expect(result.stderr).toContain('HEAD changed')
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
