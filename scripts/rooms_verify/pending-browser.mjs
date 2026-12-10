import assert from 'node:assert/strict'
import { mkdir, readFile, writeFile } from 'node:fs/promises'
import { createRequire } from 'node:module'
import path from 'node:path'

import { submitPendingShare } from './pending-share.mjs'

const requireFrontend = createRequire(new URL('../../frontend/package.json', import.meta.url))
const { chromium, expect } = requireFrontend('@playwright/test')
const state = JSON.parse(await readFile(process.argv[2], 'utf8'))
const { owner, member, app_url: appUrl, api_url: apiUrl, target_room_id: roomId } = state
for (const url of [appUrl, apiUrl]) assert.ok(['localhost', '127.0.0.1'].includes(new URL(url).hostname))
assert.notEqual(owner.id, member.id)
const timing = { timeout: 45_000 }
const detailPath = '/api/rooms/' + roomId
const grantPath = '/api/resources/room/' + roomId + '/grants'
const out = state.output_dir
await mkdir(out, { recursive: true })

async function login(browser, account) {
  const context = await browser.newContext({ baseURL: appUrl, locale: 'ko-KR', viewport: { width: 1440, height: 920 } })
  const page = await context.newPage()
  page.setDefaultTimeout(timing.timeout)
  const welcome = page.getByRole('dialog', { name: 'Moldy에 오신 것을 환영합니다', exact: true })
  await page.addLocatorHandler(welcome, () => welcome.getByRole('button', { name: '나중에', exact: true }).click())
  await page.goto('/login')
  await page.locator('#login-email').fill(account.email)
  await page.locator('#login-password').fill(account.password)
  await Promise.all([
    page.waitForURL((url) => url.pathname === '/', timing),
    page.getByRole('button', { name: '로그인', exact: true }).click(),
  ])
  const me = await context.request.get(new URL('/api/auth/me', apiUrl).href)
  assert.equal(me.status(), 200)
  assert.equal((await me.json()).id, account.id)
  const orgs = await context.request.get(new URL('/api/me/organizations', apiUrl).href)
  assert.equal(orgs.status(), 200)
  assert.deepEqual((await orgs.json()).filter((org) => org.is_active).map((org) => org.id), [state.org_id])
  return { page, api: context.request }
}

const browser = await chromium.launch()
const receipt = { status: 'failed' }
let step = 'sessions'
try {
  const author = await login(browser, owner)
  const recipient = await login(browser, member)
  const [before] = await Promise.all([
    recipient.page.waitForResponse((r) => r.request().method() === 'GET' && new URL(r.url()).pathname === detailPath, timing),
    recipient.page.goto('/projects/' + roomId),
  ])
  assert.equal(before.status(), 404)
  await expect(recipient.page.getByRole('heading', { name: '룸을 열 수 없습니다', exact: true })).toBeVisible(timing)

  step = 'pending share'
  let writes = 0
  const checks = []
  author.page.on('response', (r) => {
    const url = new URL(r.url())
    if (r.request().method() === 'POST' && url.pathname === grantPath) writes++
    if (r.request().method() === 'GET' && url.pathname.startsWith(grantPath + '/') && url.pathname.endsWith('/projection')) checks.push(r)
  })
  await author.page.bringToFront()
  const { dialog, grant } = await submitPendingShare({ ownerPage: author.page, roomId, member, expect })
  const projectionPath = grantPath + '/' + grant.grant_id + '/projection'
  async function projectionStates() {
    return Promise.all(checks.map(async (r) => {
      const url = new URL(r.url())
      assert.equal(url.pathname, projectionPath)
      assert.equal(url.searchParams.get('granted_at'), grant.granted_at)
      assert.equal(r.status(), 200)
      const body = await r.json()
      assert.equal(body.grant_id, grant.grant_id)
      return body.projection_status
    }))
  }
  await expect.poll(projectionStates, timing).toContain('pending')
  assert.equal((await recipient.api.get(new URL(detailPath, apiUrl).href)).status(), 404)
  await author.page.screenshot({ path: path.join(out, 'grant-pending.png'), animations: 'disabled' })
  await writeFile(state.pending_seen_path, 'observed\n', { flag: 'wx', mode: 0o600 })

  step = 'confirmation after releasing delayed write'
  await expect(dialog.getByText('룸 접근 권한에 반영됐어요.', { exact: true })).toBeVisible(timing)
  const states = await projectionStates()
  assert.equal(states[0], 'pending')
  assert.equal(states.at(-1), 'confirmed')
  assert.ok(states.length >= 2 && states.length <= 5)
  assert.equal(writes, 1)
  await author.page.screenshot({ path: path.join(out, 'grant-confirmed.png'), animations: 'disabled' })
  const memberRead = await recipient.api.get(new URL(detailPath, apiUrl).href)
  assert.equal(memberRead.status(), 200)
  assert.equal((await memberRead.json()).id, roomId)
  await recipient.page.bringToFront()
  await recipient.page.reload()
  await expect(recipient.page.getByRole('heading', { level: 1, name: '새 룸', exact: true })).toBeVisible(timing)
  Object.assign(receipt, {
    status: 'pass', grantWrites: writes, grantHttp: 202, projectionChecks: states,
    memberBeforeGrant: 404, memberWhilePending: 404, firstMemberReadAfterConfirmation: 200,
  })
} catch (error) {
  receipt.failedStep = step
  const details = String(error?.stack || error).replaceAll(owner.password, '[redacted]').replaceAll(member.password, '[redacted]')
  throw new Error(details)
} finally {
  await browser.close()
  await writeFile(path.join(out, 'pending-browser.json'), JSON.stringify(receipt, null, 2) + '\n')
}
