import assert from 'node:assert/strict'
import { readFileSync, writeFileSync } from 'node:fs'
import { createRequire } from 'node:module'

const frontend = createRequire(new URL('../../frontend/package.json', import.meta.url))
const { chromium, expect } = frontend('@playwright/test')
const state = JSON.parse(readFileSync(process.argv[2], 'utf8'))
const browser = await chromium.launch()
const evidence = { roles: {}, unexpectedOrigins: [], webglLoads: [] }
try {
  for (const [role, account] of Object.entries(state.accounts)) {
    const context = await browser.newContext({ baseURL: state.app_url, locale: 'ko-KR' })
    try {
      const login = await context.request.post('/api/auth/login', {
        data: { email: account.email, password: account.password },
      })
      assert.equal(login.status(), 200)
      const { csrf_token, user } = await login.json()
      assert.equal(user.id, account.id)
      const org = await context.request.post('/api/me/active-org', {
        headers: { 'X-CSRF-Token': csrf_token }, data: { org_id: state.org_id },
      })
      assert.equal(org.status(), 200)
      const page = await context.newPage()
      page.on('request', (req) => {
        const url = new URL(req.url())
        if (url.protocol.startsWith('http') && url.origin !== state.app_url && url.pathname.startsWith('/api/'))
          evidence.unexpectedOrigins.push(url.pathname)
        if (/^\/office\/assets\/(real-room-canvas|appearance-preview|view|studio|actor|measurement)-/.test(url.pathname))
          evidence.webglLoads.push(url.pathname)
      })
      const path = '/office/rooms/' + state.room_id + '?view=list'
      await page.goto(path)
      const work = page.getByRole('link', { name: state.label, exact: true })
      await expect(work).toBeVisible({ timeout: 30000 })
      const href = new URL(await work.getAttribute('href'), state.app_url)
      assert.equal(href.pathname, '/projects/' + state.room_id)
      assert.equal(href.searchParams.get('panel'), role === 'requester' ? 'assignment:' + state.assignment : null)
      if (role === 'manager') {
        const welcome = page.getByRole('dialog', { name: 'Moldy에 오신 것을 환영합니다' })
        await page.addLocatorHandler(welcome, () =>
          welcome.getByRole('button', { name: '나중에', exact: true }).click())
      }
      await work.click()
      if (role === 'requester') {
        const panel = page.getByRole('dialog', { name: '배정 상세', exact: true })
        await expect(panel.getByRole('textbox', { name: '답변', exact: true })).toBeVisible({ timeout: 30000 })
        await expect(panel.getByText('질문에 대한 답변 대기', { exact: true })).toBeVisible()
      } else {
        const thread = page.getByRole('complementary', { name: '스레드', exact: true })
        const message = thread.getByLabel('스레드 답글', { exact: true }).locator('[data-room-message-body]').filter({ hasText: state.label })
        await expect(message).toHaveText(state.label, { timeout: 30000 })
        await expect(message).toBeVisible()
        await expect(page.getByRole('dialog', { name: '배정 상세', exact: true })).toHaveCount(0)
      }
      await page.goBack()
      await expect(work).toBeVisible({ timeout: 30000 })
      await page.reload()
      await expect(work).toBeVisible({ timeout: 30000 })
      await page.screenshot({ path: state.output + '/office-' + role + '.png' })
      evidence.roles[role] = { workVisible: true, privatePanel: href.searchParams.has('panel'), back: true, reload: true }
    } finally { await context.close() }
  }
  assert.deepEqual(evidence.unexpectedOrigins, [])
  assert.deepEqual(evidence.webglLoads, [])
  writeFileSync(state.output + '/office-roster.json', JSON.stringify(evidence, null, 2))
} finally { await browser.close() }
