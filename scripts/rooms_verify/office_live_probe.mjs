import assert from 'node:assert/strict'
import { enterOffice, expect, loginOfficeContext } from './office_live_session.mjs'

export { expect }
const timing = { timeout: 45_000 }

export async function withUser(browser, fixture, role, visit, options = {}) {
  const baseURL = options.baseURL || fixture.app_url
  const loginOrigin = options.loginOrigin || baseURL
  const context = await loginOfficeContext(browser, { ...fixture, app_url: loginOrigin }, role)
  try {
    // When the access token is deliberately short-lived, only login uses the short-TTL issuer.
    // Relative browser/request URLs still navigate through the canonical production gateway.
    if (loginOrigin !== baseURL) {
      assert.equal(new URL(loginOrigin).hostname, new URL(baseURL).hostname)
      const browserContext = await browser.newContext({
        storageState: await context.storageState(), baseURL, locale: 'ko-KR', viewport: { width: 1440, height: 900 },
      })
      try { return await visit(session(browserContext, await browserContext.newPage(), baseURL)) }
      finally { await browserContext.close() }
    }
    return await visit(session(context, await context.newPage(), baseURL))
  } finally { await context.close() }
}

function session(context, page, origin) {
  async function api(method, path, data, extraHeaders = {}) {
    const url = new URL(path, origin)
    assert.equal(url.origin, new URL(origin).origin)
    const headers = { ...extraHeaders }
    if (!['GET', 'HEAD', 'OPTIONS'].includes(method)) {
      const csrf = (await context.cookies(origin)).find(cookie => cookie.name === 'moldy_csrf')
      assert.ok(csrf, 'The fixture must have a CSRF cookie')
      headers['X-CSRF-Token'] = csrf.value
    }
    return context.request.fetch(url.href, { method, data, headers })
  }
  return { context, page, api }
}

export function enterRoom(page, fixture, { roomId = fixture.room_id } = {}) {
  return enterOffice(page, roomId)
}

export function staff(page, name) {
  return page.locator('button[data-office-roster-id]').filter({ has: page.getByText(name, { exact: true }) })
}

export async function waitForOffice(page, fixture) {
  for (const id of fixture.agent_ids) await expect(page.locator(`[data-office-roster-id="${id}"]`)).toBeVisible(timing)
  await expect(page.locator('[data-office-courier-deliveries]')).toBeVisible(timing)
}

export async function expectStaffCleared(page, fixture) {
  await expect(page.locator('[data-office-roster-id], [data-office-agent-id]')).toHaveCount(0, timing)
  for (const name of Object.values(fixture.agent_names)) await expect(page.getByText(name, { exact: true })).toHaveCount(0, timing)
  if (fixture.label) await expect(page.getByText(fixture.label, { exact: true })).toHaveCount(0, timing)
}
