import assert from 'node:assert/strict'
import { createRequire } from 'node:module'
import { installRoomWire } from './timeline_browser_wire.mjs'

const frontend = createRequire(new URL('../../frontend/package.json', import.meta.url))
const { expect } = frontend('@playwright/test')
const timing = { timeout: 45_000 }

export function browserFailureSite(error) {
  return String(error?.stack).match(/(?:^|[/\\])([\w-]+\.mjs:\d+):\d+/m)?.[1] ?? 'unknown'
}

export const roomPath = (id) => '/projects/' + id
export const roomRegion = (page) => page.getByRole('region', { name: '룸 대화', exact: true })
export const roomRow = (page, id) => roomRegion(page).locator(`[data-moldy-message-id="${id}"]`)
export const roomForm = (page) => page.getByRole('form', { name: '룸 메시지 작성', exact: true })

export async function browserSession(browser, state, account, base, viewport) {
  const context = await browser.newContext({ baseURL: state.app_url, locale: 'ko-KR', viewport })
  if (base !== state.api_url) {
    await context.route(state.api_url + '/api/**', (route) => {
      const original = new URL(route.request().url())
      return route.continue({ url: new URL(original.pathname + original.search, base).href })
    })
  }
  const page = await context.newPage()
  page.setDefaultTimeout(timing.timeout)
  const roomResponses = []
  const browserErrors = []
  const roomRequests = []
  const transportFailures = []
  function keep(list, entry) {
    list.push(entry)
    if (list.length > 20) list.shift()
  }
  function roomEndpoint(request) {
    const path = new URL(request.url()).pathname
    if (path.startsWith('/api/rooms/')) return path.replace(/[0-9a-f]{8}-[0-9a-f-]{27,}/gi, '{id}')
  }
  page.on('request', (request) => {
    const path = roomEndpoint(request)
    if (path) keep(roomRequests, { method: request.method(), path })
  })
  page.on('requestfailed', (request) => {
    const path = roomEndpoint(request)
    if (path) keep(transportFailures, {
      path, failure: request.failure()?.errorText.match(/net::ERR_[\w]+/)?.[0] ?? 'other',
    })
  })
  page.on('pageerror', (error) => browserErrors.push(error.name))
  page.on('response', (response) => {
    const request = response.request()
    const path = roomEndpoint(request)
    if (path) keep(roomResponses, { method: request.method(), path, status: response.status() })
  })
  const wire = await installRoomWire(page, [state.api_url, state.second_api_url])
  const welcome = page.getByRole('dialog', { name: 'Moldy에 오신 것을 환영합니다', exact: true })
  await page.addLocatorHandler(welcome, () => welcome.getByRole('button', { name: '나중에', exact: true }).click())
  await page.goto('/login')
  await page.getByLabel('이메일', { exact: true }).fill(account.email)
  await page.locator('#login-password').fill(account.password)
  const [response] = await Promise.all([
    page.waitForResponse((r) => new URL(r.url()).pathname === '/api/auth/login' && r.request().method() === 'POST'),
    page.waitForURL((u) => u.pathname === '/'),
    page.getByRole('button', { name: '로그인', exact: true }).click(),
  ])
  assert.equal(response.status(), 200)
  const login = await response.json()
  assert.equal(login.user.id, account.id)
  const headers = { 'X-CSRF-Token': login.csrf_token }
  const org = await context.request.post(base + '/api/me/active-org', {
    data: { org_id: state.org_id }, headers,
  })
  assert.equal(org.status(), 200)
  assert.equal((await org.json()).org_id, state.org_id)
  return {
    context, page, wire, account, base, headers, roomResponses, browserErrors, roomRequests, transportFailures,
  }
}

export async function openRoom(session, id) {
  await session.page.goto(roomPath(id))
  await expect(roomRegion(session.page)).toBeVisible(timing)
  await expect(roomForm(session.page)).toBeVisible(timing)
}
