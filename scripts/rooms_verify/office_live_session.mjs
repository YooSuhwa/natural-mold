import assert from 'node:assert/strict'
import { createRequire } from 'node:module'

const frontend = createRequire(new URL('../../frontend/package.json', import.meta.url))
export const { chromium, expect } = frontend('@playwright/test')

export async function loginOfficeContext(browser, fixture, role, contextOptions = {}) {
  const account = fixture.accounts[role]
  assert.ok(account, 'Missing office fixture role ' + role)
  const context = await browser.newContext({
    baseURL: fixture.app_url,
    locale: 'ko-KR',
    reducedMotion: 'no-preference',
    viewport: { width: 1440, height: 900 },
    ...contextOptions,
  })
  try {
    const login = await context.request.post('/api/auth/login', {
      data: { email: account.email, password: account.password },
    })
    assert.equal(login.status(), 200, 'Fixture login failed for ' + role)
    const { user, csrf_token: token } = await login.json()
    assert.equal(user.id, account.id)
    const org = await context.request.post('/api/me/active-org', {
      headers: { 'X-CSRF-Token': token },
      data: { org_id: fixture.org_id },
    })
    assert.equal(org.status(), 200, 'Could not select the fixture organization')
    assert.equal((await org.json()).org_id, fixture.org_id)
    return context
  } catch (error) {
    await context.close()
    throw error
  }
}

export async function enterOffice(page, roomId, origin, activate = target => target.click()) {
  const welcome = page.getByRole('dialog', { name: 'Moldy에 오신 것을 환영합니다', exact: true })
  await page.addLocatorHandler(welcome, () =>
    activate(welcome.getByRole('button', { name: '나중에', exact: true })))
  const room = '/projects/' + roomId
  await page.goto(origin ? new URL(room, origin).href : room)
  const link = page.getByRole('link', { name: '3D로 보기', exact: true })
  const path = '/office/rooms/' + roomId
  await expect(link).toHaveAttribute('href', path, { timeout: 45_000 })
  await Promise.all([
    page.waitForURL(url => url.pathname === path && !url.search),
    activate(link),
  ])
}

export async function openOfficeDrawer(page, kind, activate = target => target.click()) {
  const selector = kind === 'roster' ? '[data-office-directory-toggle]' : '[data-office-menu-toggle]'
  const toggle = page.locator(selector)
  if (kind === 'roster') {
    await expect(page.locator('main[data-office-room-status]')).toHaveAttribute('data-office-room-status', 'ready', { timeout: 45_000 })
    // The fallback already displays the directory without a toggle.
    if (!(await page.locator('.real-office-room').count())) return
  }
  await expect(toggle).toBeVisible({ timeout: 45_000 })
  if (await toggle.getAttribute('aria-expanded') !== 'true') await activate(toggle)
  await expect(toggle).toHaveAttribute('aria-expanded', 'true')
}
