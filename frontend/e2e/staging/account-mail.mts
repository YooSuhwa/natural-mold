import { execFileSync } from 'node:child_process'
import { randomUUID } from 'node:crypto'
import { open, readFile, writeFile } from 'node:fs/promises'
import { isAbsolute, join } from 'node:path'
import { chromium } from '@playwright/test'
import { verifyAccountMail } from '../helpers/account-mail-journey'
import { createResendInbox } from './resend-inbox'

type RunStatus = 'passed' | 'failed' | 'not_run'

function httpsOrigin(value: string | undefined) {
  const url = new URL(value ?? '')
  if (
    url.protocol !== 'https:' ||
    url.pathname !== '/' ||
    url.username ||
    url.password ||
    url.search ||
    url.hash ||
    ['moldyai.com', 'www.moldyai.com'].includes(url.hostname)
  ) {
    throw new Error('staging_origin_invalid')
  }
  return url.origin
}

async function statusFile(path: string): Promise<RunStatus | undefined> {
  try {
    const { status }: { status?: RunStatus } = JSON.parse(await readFile(path, 'utf8'))
    return status
  } catch (error) {
    if (error instanceof Error && 'code' in error && error.code === 'ENOENT') return undefined
    throw error
  }
}

async function main() {
  const started = Date.now()
  const runId = randomUUID()
  const env = process.env
  const key = env.RESEND_E2E_API_KEY
  delete env.RESEND_E2E_API_KEY
  delete env.DEBUG
  delete env.PWDEBUG
  const commit = /^[a-f0-9]{40}$/.test(env.ACCOUNT_E2E_COMMIT ?? '')
    ? env.ACCOUNT_E2E_COMMIT
    : undefined
  let stage = 'configuration'
  let result: RunStatus = 'not_run'
  let successFile: string | undefined
  const logResult = () =>
    console.log(
      JSON.stringify({ status: result, stage, runId, commit, elapsedMs: Date.now() - started }),
    )
  try {
    const publicOrigin = httpsOrigin(env.ACCOUNT_E2E_STAGING_ORIGIN)
    const apiOrigin = httpsOrigin(env.ACCOUNT_E2E_STAGING_API_ORIGIN ?? publicOrigin)
    const inboxDomain = env.RESEND_E2E_INBOX_DOMAIN?.toLowerCase()
    const from = env.ACCOUNT_E2E_STAGING_FROM?.toLowerCase()
    const reserve = Number(env.ACCOUNT_E2E_EMAIL_RESERVE)
    const stateDir = env.ACCOUNT_E2E_STATE_DIR
    const deploymentId = env.ACCOUNT_E2E_DEPLOYMENT_ID
    if (
      !commit ||
      !deploymentId ||
      !/^[a-zA-Z0-9_-]{16,80}$/.test(deploymentId) ||
      !key ||
      !inboxDomain ||
      !/^[a-z0-9][a-z0-9-]*\.resend\.app$/.test(inboxDomain) ||
      !from ||
      !/^[^\s@<>]+@[^\s@<>]+$/.test(from) ||
      !env.ACCOUNT_E2E_EMAIL_RESERVE?.trim() ||
      !Number.isSafeInteger(reserve) ||
      reserve < 0 ||
      !stateDir ||
      !isAbsolute(stateDir)
    ) {
      return
    }

    stage = 'deployment'
    if (execFileSync('git', ['rev-parse', 'HEAD'], { encoding: 'utf8' }).trim() !== commit) return
    const marker = await fetch(`${publicOrigin}/.well-known/moldy-account-e2e.json`, {
      redirect: 'error',
      signal: AbortSignal.timeout(8000),
      cache: 'no-store',
    })
    if (!marker.ok) return
    const deployment = await marker.json()
    if (
      deployment.commit !== commit ||
      deployment.deploymentId !== deploymentId ||
      deployment.apiOrigin !== apiOrigin
    ) {
      return
    }

    stage = 'commit_history'
    successFile = join(stateDir, `account-mail-${commit}.json`)
    if ((await statusFile(successFile)) === 'passed') return

    stage = 'daily_limit'
    const today = new Date(started).toISOString().slice(0, 10)
    const dayFile = join(stateDir, `account-mail-${today}.lock`)
    try {
      const daily = await open(dayFile, 'wx', 0o600)
      await daily.close()
    } catch (error) {
      if (error instanceof Error && 'code' in error && error.code === 'EEXIST') return
      throw error
    }

    stage = 'resend_quota'
    const inbox = createResendInbox(key, from)
    if (!(await inbox.hasQuota(reserve))) return

    stage = 'browser'
    result = 'failed'
    const browser = await chromium.launch({ chromiumSandbox: true })
    const timeout = setTimeout(() => void browser.close().catch(() => {}), 180_000)
    try {
      await verifyAccountMail({
        browser,
        baseURL: publicOrigin,
        apiBase: apiOrigin,
        email: `account-mail-${runId}@${inboxDomain}`,
        receivedMail: inbox.receive,
        onStage: (phase) => {
          stage = phase
        },
      })
    } finally {
      clearTimeout(timeout)
      await browser.close()
    }
    stage = 'complete'
    await writeFile(successFile, JSON.stringify({ status: 'passed', runId, commit }), {
      flag: 'wx',
      mode: 0o600,
    })
    result = 'passed'
  } catch {
    return
  } finally {
    logResult()
    process.exitCode = result === 'passed' ? 0 : result === 'not_run' ? 75 : 1
  }
}

await main()
