import assert from 'node:assert/strict'
import path from 'node:path'
import { chromium, enterOffice, expect, loginOfficeContext } from './office_live_session.mjs'

const timeout = { timeout: 45_000 }
const touch = { viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true }

async function rosterIds(page, expected) {
  const rows = page.locator('[data-office-roster-id]')
  await expect(rows).toHaveCount(expected.length, timeout)
  const ids = await rows.evaluateAll(elements => elements.map(el => el.dataset.officeRosterId))
  assert.deepEqual(ids.sort(), [...expected].sort(), 'Rendered roster must match this room')
  return ids
}

async function fitsViewport(page) {
  const size = await page.evaluate(() => ({
    viewport: document.documentElement.clientWidth,
    document: document.documentElement.scrollWidth,
  }))
  assert.ok(size.document <= size.viewport + 1, 'Horizontal scroll hides room content')
  return size
}

export async function runOfficeTouch(browser, fixture, output) {
  const role = 'requester'
  const id = fixture.scripted_recipient_agent_id
  const context = await loginOfficeContext(browser, fixture, role, touch)
  try {
    const page = await context.newPage()
    await enterOffice(page, fixture.room_id)
    const ids = await rosterIds(page, fixture.agent_ids)
    await expect(page.locator('.real-room-canvas canvas')).toBeVisible(timeout)
    const hasTouch = await page.evaluate(() => navigator.maxTouchPoints > 0)
    assert.ok(hasTouch)
    await page.screenshot({ path: path.join(output, 'office-live-touch.png') })
    const row = page.locator('[data-office-roster-id="' + id + '"]')
    await row.tap()
    const panel = page.getByRole('region', { name: fixture.agent_names[id] + ' 업무', exact: true })
    await expect(panel).toBeVisible(timeout)
    const link = panel.getByRole('link', { name: fixture.label, exact: true })
    await expect(link).toBeVisible(timeout)
    const target = new URL(await link.getAttribute('href'), fixture.app_url)
    assert.equal(target.searchParams.get('panel'), 'assignment:' + fixture.assignment)
    const size = await fitsViewport(page)
    assert.equal(size.viewport, touch.viewport.width)
    return { role, viewport: size.viewport, rosterCount: ids.length, touch: true, workDetail: true }
  } finally {
    await context.close()
  }
}

export async function runOfficeNoWebGL(fixture, output) {
  const browser = await chromium.launch({ args: ['--disable-webgl'] })
  const evidence = {}
  try {
    for (const role of ['manager', 'requester']) {
      const context = await loginOfficeContext(browser, fixture, role, role === 'requester' ? touch : {})
      try {
        const page = await context.newPage()
        const pageErrors = []
        page.on('pageerror', error => pageErrors.push(error.name))
        await enterOffice(page, fixture.room_id)
        const noWebGL = await page.evaluate(() => !document.createElement('canvas').getContext('webgl2'))
        assert.ok(noWebGL, 'This pass must exercise a browser without WebGL2')
        await expect(page.getByText('이 기기에서 3D 장면을 열 수 없습니다. 직원 명단을 이용해 주세요.', { exact: true }))
          .toBeVisible(timeout)
        const ids = await rosterIds(page, fixture.agent_ids)
        const work = page.getByRole('link', { name: fixture.label, exact: true })
        await expect(work).toBeVisible(timeout)
        const href = new URL(await work.getAttribute('href'), fixture.app_url)
        assert.equal(href.pathname, '/projects/' + fixture.room_id)
        assert.equal(href.searchParams.get('panel'), role === 'requester' ? 'assignment:' + fixture.assignment : null)
        await fitsViewport(page)
        await page.screenshot({ path: path.join(output, 'office-live-no-webgl-' + role + '.png') })
        await work.click()
        if (role === 'requester') {
          const panel = page.getByRole('dialog', { name: '배정 상세', exact: true })
          await expect(panel.getByRole('textbox', { name: '답변', exact: true })).toBeVisible(timeout)
        } else {
          const thread = page.getByRole('complementary', { name: '스레드', exact: true })
          const message = thread.getByLabel('스레드 답글', { exact: true })
            .locator('[data-room-message-body]').filter({ hasText: fixture.label })
          await expect(message).toBeVisible(timeout)
          await expect(message).toContainText(fixture.label)
          await expect(page.getByRole('dialog', { name: '배정 상세', exact: true })).toHaveCount(0)
        }
        assert.deepEqual(pageErrors, [])
        evidence[role] = { noWebGL, rosterCount: ids.length, opened: role === 'requester' ? 'assignment' : 'thread' }
      } finally {
        await context.close()
      }
    }
  } finally {
    await browser.close()
  }
  return evidence
}

export async function runOfficeBack(fixture) {
  const browser = await chromium.launch({
    channel: 'chromium',
    ignoreDefaultArgs: ['--disable-back-forward-cache'],
  })
  try {
    const context = await loginOfficeContext(browser, fixture, 'manager')
    await context.addInitScript(() => {
      window.addEventListener('pageshow', event => {
        if (event.persisted) document.documentElement.dataset.restoredFromHistory = 'true'
      })
    })
    const page = await context.newPage()
    await enterOffice(page, fixture.room_id)
    const id = fixture.agent_with_appearance
    const officePath = '/office/rooms/' + fixture.room_id
    const row = page.locator('[data-office-roster-id="' + id + '"]')
    await row.click()
    const panel = page.getByRole('region', { name: fixture.agent_names[id] + ' 업무', exact: true })
    const original = panel.getByRole('link', { name: '룸에서 전체 보기', exact: true })
    const href = new URL(await original.getAttribute('href'), fixture.app_url)
    assert.equal(href.pathname, '/projects/' + fixture.room_id)
    assert.equal(href.searchParams.get('panel'), 'agent:' + id)
    await Promise.all([page.waitForURL(href.href), original.click()])
    await Promise.all([
      page.waitForURL(url => url.pathname === officePath, { waitUntil: 'commit' }),
      page.evaluate(() => history.back()),
    ])
    await expect(page.locator('html')).toHaveAttribute('data-restored-from-history', 'true', timeout)
    await expect(panel.locator('[data-office-panel-title]')).toBeFocused(timeout)
    await expect(row).toHaveAttribute('aria-expanded', 'true')
    return { cachedDocumentRestored: true, sameEmployeePanel: true, focusRestored: true }
  } finally {
    await browser.close()
  }
}
