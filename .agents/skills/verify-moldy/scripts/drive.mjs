#!/usr/bin/env node
// Run one journey against a verify-moldy run and capture evidence.
//   node drive.mjs <journey.mjs | journey-name> [--run <run-id>] [--headed]
// A journey is an ES module: `export default async function (ctx) {...}` and an
// optional `export const options = { loggedOut: true }`.
// ctx = { page, context, api, state, step, expect, scriptedModelId, appUrl, apiUrl }
//   step(name)      -> screenshot + ARIA snapshot + log line, numbered in order
//   api.get/post/patch/delete(path, data?) -> JSON (CSRF header added for mutations)
// Evidence: .verify-moldy/runs/<id>/evidence/<journey>-<time>/ (result.json, NN-*.png,
// NN-*.aria.yml, steps.jsonl, console.jsonl, trace.zip). Exit 0 only on pass.
import { createRequire } from 'node:module'
import fs from 'node:fs'
import path from 'node:path'
import { execFileSync } from 'node:child_process'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { checkEvidence } from './evidence.mjs'

const skillDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const repo = execFileSync('git', ['-C', skillDir, 'rev-parse', '--show-toplevel']).toString().trim()
const require = createRequire(path.join(repo, 'frontend', 'package.json'))
const { chromium, expect } = require('@playwright/test')

const args = process.argv.slice(2).flatMap((arg) =>
  arg.startsWith('--run=') ? ['--run', arg.slice('--run='.length)] : [arg],
)
const flag = (name) => {
  const i = args.indexOf(name)
  if (i === -1) return undefined
  const value = args[i + 1]
  if (!value || value.startsWith('--') || args.lastIndexOf(name) !== i) throw new Error('Invalid run ID')
  args.splice(i, 2)
  return value
}
const runId = flag('--run')
const headed = args.includes('--headed') ? (args.splice(args.indexOf('--headed'), 1), true) : false
if (runId && !/^[a-zA-Z0-9][a-zA-Z0-9_-]*$/.test(runId)) throw new Error('Invalid run ID')
const journeyArg = args[0]
if (!journeyArg || journeyArg.startsWith('-') || args.length !== 1) {
  console.error('usage: drive.mjs <journey.mjs|name> [--run <run-id>] [--headed]')
  process.exit(64)
}

const state = Object.fromEntries(
  execFileSync('bash', ['-ec', `
    source "$1"
    shift
    dir="$(resolve_run_dir "$@")"
    set -a
    load_state "$dir"
    env -0
  `, 'verify-moldy-state', path.join(skillDir, 'scripts/lib.sh'), ...(runId ? [runId] : [])], {
    env: { PATH: process.env.PATH, VERIFY_RUN_ID: process.env.VERIFY_RUN_ID ?? '' },
  })
    .toString()
    .split('\0')
    .filter((line) => line.includes('='))
    .map((line) => {
      const i = line.indexOf('=')
      return [line.slice(0, i), line.slice(i + 1)]
    }),
)
const runDir = state.RUN_DIR
if (path.dirname(fs.realpathSync(runDir)) !== path.join(repo, '.verify-moldy/runs')) {
  throw new Error('Invalid verification directory')
}
if (state.WORK !== path.join(runDir, '.moldy-test-run.verify') ||
    state.APP_URL !== state.API_URL || !/^https:\/\/verify-[a-f0-9]{24}\.moldy\.localhost:\d+$/.test(state.APP_URL)) {
  throw new Error('Expected an isolated verify-moldy Portless run')
}
if (fs.existsSync(path.join(runDir, 'CLEANED'))) {
  console.error(`run ${state.RUN_ID} was cleaned up; start a new one with up.sh`)
  process.exit(2)
}

const currentRev = execFileSync('git', ['-C', repo, 'rev-parse', '--short', 'HEAD']).toString().trim()
if (state.GIT_REV !== currentRev) {
  throw new Error('HEAD changed since launch. Stop this run and start a new one with up.sh.')
}
const locale = state.FIXTURE_LOCALE ?? 'ko'
if (!['ko', 'en'].includes(locale)) throw new Error('Expected a ko or en verification run')
const messages = JSON.parse(fs.readFileSync(path.join(repo, 'frontend', 'messages', `${locale}.json`), 'utf8'))

const { examples, checkCapture } = await import(pathToFileURL(path.join(repo, 'frontend/e2e/captures/shareable.cjs')).href)
const example = examples[locale]

const journeyPath = fs.existsSync(journeyArg)
  ? path.resolve(journeyArg)
  : path.join(skillDir, 'journeys', `${journeyArg.replace(/\.mjs$/, '')}.mjs`)
const journeyName = path.basename(journeyPath, '.mjs')
const journey = await import(pathToFileURL(journeyPath).href)
const stamp = new Date().toISOString().replace(/[:.]/g, '-')
const outDir = path.join(runDir, 'evidence', `${journeyName}-${stamp}`)
fs.mkdirSync(outDir, { recursive: true })
fs.writeFileSync(path.join(outDir, 'console.jsonl'), '')
const appendJsonl = (file, record) =>
  fs.appendFileSync(path.join(outDir, file), `${JSON.stringify(record)}\n`)

const { chromiumTrustArgs } = await import(pathToFileURL(path.join(repo, 'frontend/scripts/portless-browser.mjs')).href)
const { setDefaultCACertificates, getCACertificates } = await import('node:tls')
setDefaultCACertificates([...getCACertificates('default'), fs.readFileSync(path.join(state.WORK, 'tls/ca.crt'), 'utf8')])
const browser = await chromium.launch({ headless: !headed, args: chromiumTrustArgs(state.WORK) })
const context = await browser.newContext({
  baseURL: state.APP_URL,
  locale: locale === 'en' ? 'en-US' : 'ko-KR',
  timezoneId: 'Asia/Seoul',
  viewport: { width: 1440, height: 900 },
})
await context.addCookies([{ name: 'moldy_locale', value: locale, url: state.APP_URL }])
await context.tracing.start({ screenshots: true, snapshots: true })
// Same dismissals the E2E suite uses so onboarding/welcome overlays do not cover the app.
await context.addInitScript(() => {
  window.sessionStorage.setItem('moldy.onboarding_dismissed', '1')
  window.sessionStorage.setItem('moldy.super_user_welcomed', '1')
})

let csrf = ''
async function apiCall(method, urlPath, data) {
  const response = await context.request.fetch(`${state.API_URL}${urlPath}`, {
    method,
    data,
    headers: method === 'GET' ? {} : { 'X-CSRF-Token': csrf },
  })
  const text = await response.text()
  if (!response.ok()) throw new Error(`${method} ${urlPath} -> ${response.status()} ${text.slice(0, 300)}`)
  return text ? JSON.parse(text) : null
}
const api = {
  get: (p) => apiCall('GET', p),
  post: (p, d) => apiCall('POST', p, d ?? {}),
  patch: (p, d) => apiCall('PATCH', p, d ?? {}),
  delete: (p) => apiCall('DELETE', p),
}
async function apiLogin() {
  const response = await context.request.post(`${state.API_URL}/api/auth/login`, {
    data: { email: state.USER_EMAIL, password: state.USER_PASSWORD },
  })
  if (!response.ok()) throw new Error(`API login failed: ${response.status()}`)
  csrf = (await response.json()).csrf_token
}

const page = await context.newPage()
page.on('console', (msg) => {
  if (msg.type() === 'error' || msg.type() === 'warning')
    appendJsonl('console.jsonl', { type: msg.type(), text: msg.text(), url: page.url() })
})
page.on('pageerror', (err) => appendJsonl('console.jsonl', { type: 'pageerror', text: String(err) }))
page.on('response', (res) => {
  if (res.status() >= 500) appendJsonl('console.jsonl', { type: 'http5xx', status: res.status(), url: res.url() })
})

let stepNo = 0
async function step(name, note = '') {
  stepNo += 1
  const base = `${String(stepNo).padStart(2, '0')}-${name.replace(/[^a-z0-9-]+/gi, '-')}`
  if (name !== 'failure') await checkCapture(page.locator('body'))
  await page.screenshot({
    path: path.join(outDir, `${base}.png`),
    fullPage: false,
    caret: 'initial',
    style: 'nextjs-portal{display:none}',
  })
  const aria = await page.locator('body').ariaSnapshot()
  fs.writeFileSync(path.join(outDir, `${base}.aria.yml`), aria)
  appendJsonl('steps.jsonl', { step: stepNo, name, note, url: page.url(), at: new Date().toISOString() })
  console.log(`  step ${stepNo}: ${name} ${note}`)
}
async function scriptedModelId() {
  const models = await api.get('/api/models')
  const model = models.find((m) => m.provider === 'e2e_scripted' && m.model_name === 'document-artifact-scripted')
  if (!model) throw new Error('scripted model not seeded')
  return model.id
}

const result = { journey: journeyName, locale, run: state.RUN_ID, rev: state.GIT_REV, app: state.APP_URL, startedAt: new Date().toISOString() }
let exitCode = 0
console.log(`drive ${journeyName} on run ${state.RUN_ID} (${state.APP_URL})`)
try {
  if (!journey.options?.loggedOut) await apiLogin()
  const ctx = { page, context, api, state, locale, messages, example, step, expect, scriptedModelId, appUrl: state.APP_URL, apiUrl: state.API_URL, outDir, apiLogin }
  result.output = (await journey.default(ctx)) ?? null
  expect(new URL(page.url()).origin).toBe(state.APP_URL)
  const health = await context.request.get('/api/health')
  expect(health.status()).toBe(200)
  expect(health.headers()['x-portless']).toBe('1')
  const cookies = await context.cookies(state.APP_URL)
  expect(cookies).toContainEqual(expect.objectContaining({
    name: 'moldy_at', secure: true, httpOnly: true, domain: new URL(state.APP_URL).hostname,
  }))
} catch (error) {
  exitCode = 1
  result.error = String(error?.stack ?? error)
  await step('failure').catch(() => {})
} finally {
  try {
    await context.tracing.stop({ path: path.join(outDir, 'trace.zip') })
  } catch (error) {
    result.error ??= String(error)
    exitCode = 1
  }
  try {
    await browser.close()
    checkEvidence(outDir)
  } catch (error) {
    result.error ??= String(error)
    exitCode = 1
  }
  result.status = exitCode ? 'fail' : 'pass'
  result.finishedAt = new Date().toISOString()
  fs.writeFileSync(path.join(outDir, 'result.json'), JSON.stringify(result, null, 2))
}
console.log(`${result.status.toUpperCase()}  evidence: ${outDir}`)
if (result.error) console.error(result.error)
process.exit(exitCode)
