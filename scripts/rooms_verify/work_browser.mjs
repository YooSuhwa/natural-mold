import assert from 'node:assert/strict'
import { readFile, writeFile } from 'node:fs/promises'
import { createRequire } from 'node:module'
import path from 'node:path'

const requireFrontend = createRequire(new URL('../../frontend/package.json', import.meta.url))
const { chromium, expect } = requireFrontend('@playwright/test')
const state = JSON.parse(await readFile(process.argv[2], 'utf8'))
for (const url of [state.app_url, state.api_url]) {
  assert.equal(new URL(url).hostname, '127.0.0.1')
}
assert.notEqual(state.requester.id, state.manager.id)
const timeout = 45_000
const timing = { timeout }
const assignmentPath = '/projects/' + state.room_id + '?assignment=' + state.assignment_id
const decisionPath = '/api/approvals/' + state.approval_id + '/decision'
const api = (pathname) => new URL(pathname, state.api_url).href
const hidden = [
  ...[state.hidden_id, state.hidden_run_id].flatMap((id) => [id, id.replaceAll('-', '')]),
  'resolve_relative_date',
]
const report = { status: 'failed' }
const browser = await chromium.launch()
let step = 'sign-in'

function safeProjection(value) {
  const serialized = JSON.stringify(value).toLowerCase()
  for (const field of hidden) assert.ok(!serialized.includes(field), 'Internal execution data in projection')
}

function responseFor(method, pathname, statusFilter) {
  return (response) => {
    const url = new URL(response.url())
    return response.request().method() === method && url.pathname === pathname &&
      (!statusFilter || url.searchParams.get('status') === statusFilter)
  }
}

async function session(account) {
  const context = await browser.newContext({
    baseURL: state.app_url, locale: 'ko-KR', viewport: { width: 1440, height: 940 },
  })
  const page = await context.newPage()
  page.setDefaultTimeout(timeout)
  const welcome = page.getByRole('dialog', { name: 'Moldy에 오신 것을 환영합니다', exact: true })
  await page.addLocatorHandler(welcome, () => welcome.getByRole('button', { name: '나중에', exact: true }).click())
  await page.goto('/login')
  await page.getByLabel('이메일', { exact: true }).fill(account.email)
  await page.locator('#login-password').fill(account.password)
  const [login] = await Promise.all([
    page.waitForResponse(responseFor('POST', '/api/auth/login'), timing),
    page.waitForURL((url) => url.pathname === '/', timing),
    page.getByRole('button', { name: '로그인', exact: true }).click(),
  ])
  assert.equal(login.status(), 200)
  const { user, csrf_token: csrf } = await login.json()
  assert.equal(user.id, account.id)
  const headers = { 'X-CSRF-Token': csrf }
  const org = await context.request.post(api('/api/me/active-org'), { data: { org_id: state.org_id }, headers })
  assert.equal(org.status(), 200)
  assert.equal((await org.json()).org_id, state.org_id)
  const requests = []
  page.on('request', (r) => {
    const url = new URL(r.url())
    requests.push([r.method(), url.pathname + url.search])
  })
  return { context, page, headers, requests }
}

async function list(page) {
  const [response] = await Promise.all([
    page.waitForResponse(responseFor('GET', '/api/approvals', 'pending'), timing),
    page.goto('/approvals'),
  ])
  assert.equal(response.status(), 200)
  await expect(page.getByRole('heading', { name: '승인함', exact: true })).toBeVisible(timing)
  const { items } = await response.json()
  safeProjection(items)
  return items
}

async function bell(page) {
  const [response] = await Promise.all([
    page.waitForResponse(responseFor('GET', '/api/notifications'), timing),
    page.getByTestId('notifications-bell').click(),
  ])
  assert.equal(response.status(), 200)
  await expect(page.getByRole('menu')).toBeVisible(timing)
  const { items } = await response.json()
  safeProjection(items)
  return items.filter((item) => item.payload.source === 'room')
}

async function managerSession(manager) {
  const { page, context, headers } = manager
  assert.deepEqual(await list(page), [])
  await expect(page.getByText('기다리는 승인 요청이 없어요', { exact: true })).toBeVisible(timing)
  await expect(page.getByRole('button', { name: '결정 보내기', exact: true })).toHaveCount(0)
  assert.deepEqual(await bell(page), [])
  await expect(page.getByRole('menuitem').filter({ hasText: '승인이 필요한 룸 작업이 있어요' })).toHaveCount(0)
  const denied = await context.request.post(api(decisionPath), { data: { decisions: [{ type: 'approve' }] }, headers })
  assert.equal(denied.status(), 404)
  assert.equal((await context.request.get(api('/api/conversations/' + state.hidden_id))).status(), 404)
  return { inboxCards: 0, roomBellRows: 0, decisionHttp: denied.status() }
}

async function followBell(requester) {
  const { page } = requester
  step = 'requester bell'
  const notifications = await bell(page)
  assert.equal(notifications.length, 1)
  const [notice] = notifications
  assert.equal(notice.kind, 'approval.requested')
  assert.equal(notice.target.accessible, true)
  assert.equal(notice.link, assignmentPath)
  const menuRow = page.getByRole('menuitem').filter({ hasText: '승인이 필요한 룸 작업이 있어요' })
  await expect(menuRow).toHaveAttribute('data-notification-id', notice.id, timing)
  await Promise.all([
    page.waitForURL((url) => url.pathname + url.search === assignmentPath, timing),
    menuRow.click(),
  ])
  assert.ok(!requester.requests.some(([method, pathname]) =>
    method === 'POST' && pathname === '/api/notifications/' + notice.id + '/read'))
}

async function requesterSession(requester) {
  const { page, context } = requester
  const items = await list(page)
  assert.equal(items.length, 1)
  const [item] = items
  assert.equal(item.id, state.approval_id)
  assert.equal(item.source, 'room')
  assert.equal(item.conversation_id, null)
  assert.equal(item.assignment_id, state.assignment_id)
  assert.equal(item.room_id, state.room_id)
  assert.deepEqual(item.actions.map((row) => [row.name, row.args, row.description, row.allowed_decisions]),
    [['<redacted>', null, null, ['approve', 'reject']]])
  await followBell(requester)
  step = 'requester approval card'
  await list(page)
  const openRoom = page.getByRole('link', { name: '룸에서 보기', exact: true })
  const card = page.locator('li').filter({ has: openRoom })
  await expect(openRoom).toHaveAttribute('href', assignmentPath, timing)
  await expect(card.getByText('작업 1', { exact: true })).toBeVisible(timing)
  await expect(card.getByText('도구 이름과 실행 인자는 이 화면에서 숨겨요.', { exact: true })).toBeVisible(timing)
  await expect(card.getByRole('button', { name: '수정', exact: true })).toHaveCount(0)
  safeProjection(await page.locator('main').innerText())
  safeProjection(await page.locator('a').evaluateAll((links) => links.map((link) => link.getAttribute('href'))))
  const reject = card.getByRole('button', { name: '거절', exact: true })
  await reject.click()
  // Headless Chromium keeps both tabs visible. Trigger the foreground event and
  // wait for the ordinary query to reauthorize the card against the real API.
  const [refreshed] = await Promise.all([
    page.waitForResponse(responseFor('GET', '/api/approvals', 'pending'), timing),
    page.evaluate(() => window.dispatchEvent(new Event('visibilitychange'))),
  ])
  assert.equal(refreshed.status(), 200)
  const refreshedPage = await refreshed.json()
  safeProjection(refreshedPage)
  assert.deepEqual(refreshedPage.items.map((row) => row.id), [state.approval_id])
  await expect(reject).toHaveAttribute('aria-pressed', 'true', timing)
  await card.screenshot({ path: path.join(state.output, 's15-requester-card.png'), animations: 'disabled' })
  await card.getByRole('button', { name: '승인', exact: true }).click()
  step = 'requester decision'
  const [decision] = await Promise.all([
    page.waitForResponse(responseFor('POST', decisionPath), timing),
    card.getByRole('button', { name: '결정 보내기', exact: true }).click(),
  ])
  assert.equal(decision.status(), 200)
  assert.deepEqual(decision.request().postDataJSON(), { decisions: [{ type: 'approve' }] })
  const decided = await decision.json()
  safeProjection(decided)
  assert.equal(decided.id, state.approval_id)
  assert.equal(decided.status, 'approved')
  await expect(page.getByText('기다리는 승인 요청이 없어요', { exact: true })).toBeVisible(timing)
  await page.getByRole('tab', { name: '처리됨', exact: true }).click()
  await expect(page.getByText('승인됨', { exact: true })).toBeVisible(timing)
  await expect(openRoom).toHaveAttribute('href', assignmentPath, timing)
  assert.equal((await context.request.get(api('/api/conversations/' + state.hidden_id))).status(), 404)
  return { pendingCards: items.length, roomBellRows: 1, roomAssignmentNavigation: true,
    keptDecisionAfterVisibilityRecheck: true,
    decisionHttp: decision.status(), doneStatus: decided.status, hiddenConversationHttp: 404,
    cardScreenshot: 's15-requester-card.png' }
}

try {
  const manager = await session(state.manager)
  const requester = await session(state.requester)
  step = 'manager visibility'
  report.manager = await managerSession(manager)
  step = 'requester inbox'
  report.requester = await requesterSession(requester)
  for (const { requests } of [manager, requester]) safeProjection(requests)
  report.signIn = 'two isolated browser contexts, login form'
  report.foregroundRecheck = 'visibilitychange event and authenticated approval list response'
  report.internalExecutionLinks = 0
  report.status = 'passed'
} catch (error) {
  report.failedStep = step
  throw error
} finally {
  await browser.close()
  await writeFile(path.join(state.output, 's15-browser.json'), JSON.stringify(report, null, 2) + '\n')
}
