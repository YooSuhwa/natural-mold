import { execFileSync } from 'node:child_process'
import path from 'node:path'
import { test, expect } from '@playwright/test'
import { z } from 'zod'
import { API_BASE, apiGetJson, apiPostJson, loginApi } from './fixtures'
import { registerOrgMember } from './helpers/member-session'
import { scriptedModelId } from './captures/_capture-helpers'

test.use({ timezoneId: 'Asia/Seoul', locale: 'ko-KR' })

const resource = z.object({ id: z.string().uuid() })
const memberships = z.array(resource.extend({ is_active: z.boolean() }))

test('일반 사용자의 채팅 링·모바일 시트·설정이 현재 조직의 같은 예산을 보여준다', async ({
  browser,
  request,
  baseURL,
}, testInfo) => {
  test.setTimeout(180_000)
  const admin = await loginApi(request)
  const context = await browser.newContext({
    baseURL,
    timezoneId: 'Asia/Seoul',
    locale: 'ko-KR',
    viewport: { width: 1280, height: 900 },
  })
  try {
    const page = await context.newPage()
    const member = await registerOrgMember(page, request, admin)
    const csrf = { 'X-CSRF-Token': member.csrf_token }
    const org = memberships
      .parse(await apiGetJson(request, API_BASE + '/api/me/organizations'))
      .find((o) => o.is_active)
    if (!org) throw new Error('Missing active test organization')
    await apiPostJson(page.request, API_BASE + '/api/me/active-org', csrf, { org_id: org.id })
    const agent = resource.parse(
      await apiPostJson(page.request, API_BASE + '/api/agents', csrf, {
        name: '사용량 검수',
        system_prompt: '짧게 대답해 주세요.',
        model_id: await scriptedModelId(request),
      }),
    )
    const conversation = resource.parse(
      await apiPostJson(
        page.request,
        API_BASE + '/api/agents/' + agent.id + '/conversations',
        csrf,
        { title: '사용량 검수' },
      ),
    )
    const policyUrl =
      API_BASE +
      '/api/usage-limits?' +
      new URLSearchParams({ scope: 'user', id: member.user.id, org_id: org.id })
    async function setLimit(week: string) {
      const saved = await request.get(policyUrl)
      const response = await request.put(policyUrl, {
        headers: { ...admin, 'If-Match': saved.headers().etag },
        data: { weekly_spend_limit: week, monthly_spend_limit: '50' },
      })
      expect(response.status(), await response.text()).toBe(200)
    }
    await setLimit('20')
    const today = new Date().toISOString().slice(0, 10)
    const backend = process.env.MOLDY_BACKEND_SOURCE_ROOT ?? path.resolve('../backend')
    execFileSync(process.env.MOLDY_GATE_PYTHON ?? path.join(backend, '.venv/bin/python'), [
      path.resolve('e2e/helpers/member-usage-postings.py'),
      member.user.id,
      org.id,
      agent.id,
      today,
      '25',
      '12.50',
    ])
    await page.goto('/agents/' + agent.id + '/conversations/' + conversation.id)
    const ring = page.getByRole('button', { name: /컨텍스트와 사용 한도 열기/ })
    await ring.focus()
    await page.keyboard.press('Enter')
    const dialog = page.getByRole('dialog')
    await expect(dialog.getByText('$7.50 남음')).toBeVisible()
    await expect(dialog.getByText('$37.50 남음')).toBeVisible()
    await page.screenshot({
      path: testInfo.outputPath('desktop-budget.png'),
      animations: 'disabled',
    })
    await page.keyboard.press('Escape')
    await expect(ring).toBeFocused()
    await page.setViewportSize({ width: 390, height: 844 })
    await ring.click()
    const handle = dialog.getByRole('button', { name: '사용량 시트 크기 조절' })
    const link = dialog.getByRole('link', { name: '설정에서 사용량 보기' })
    await expect(handle).toHaveAttribute('aria-expanded', 'false')
    await expect(link).toHaveCount(0)
    async function drag(delta: number) {
      const box = await handle.boundingBox()
      if (!box) throw new Error('Missing budget sheet handle')
      const x = box.x + box.width / 2,
        y = box.y + box.height / 2
      await page.mouse.move(x, y)
      await page.mouse.down()
      await page.mouse.move(x, y + delta, { steps: 6 })
      await page.mouse.up()
    }
    await drag(-64)
    await expect(link).toBeVisible()
    await page.screenshot({
      path: testInfo.outputPath('mobile-budget.png'),
      animations: 'disabled',
    })
    await drag(64)
    await expect(link).toHaveCount(0)
    await handle.focus()
    await page.keyboard.press('ArrowUp')
    await expect(link).toBeVisible()
    await link.click()
    await expect(page).toHaveURL(/\/settings\/usage$/)
    for (const value of ['$7.50', '$7.50 남음', '$37.50 남음', '625,000', '25', '$0.50']) {
      await expect(page.getByText(value, { exact: true }).first()).toBeVisible()
    }
    await expect(page.getByText(/^청구 월/)).toContainText(/9:00/)
    await page.screenshot({
      path: testInfo.outputPath('usage-settings.png'),
      animations: 'disabled',
    })
    await setLimit('0')
    await expect(
      page.getByText('관리자가 한도를 변경하면 사용할 수 있어요', { exact: false }),
    ).toBeVisible({ timeout: 35_000 })
    await page.goto('/agents/' + agent.id + '/conversations/' + conversation.id)
    const composer = page.locator('textarea[data-moldy-composer-input="true"]:visible')
    await composer.fill('사용 한도 확인')
    const denied = page.waitForResponse(
      (response) =>
        response.request().method() === 'POST' &&
        response.status() === 429 &&
        response.url().includes(conversation.id),
    )
    await composer.press('Enter')
    const reply = await denied
    expect((await reply.json()).error).toMatchObject({
      code: 'quota_exceeded',
      details: {
        blocking_reasons: ['week'],
        recovery: 'policy_change',
        retry_at: null,
      },
    })
    await expect(page.getByRole('status').filter({ hasText: '주간 한도 소진' })).toContainText(
      '관리자가 한도를 변경하면',
    )
    // Near exhaustion every provider check reads the committed ledger, including resume.
    await setLimit('13')
    const second = resource.parse(
      await apiPostJson(
        page.request,
        API_BASE + '/api/agents/' + agent.id + '/conversations',
        csrf,
        { title: '실행 중 한도 소진' },
      ),
    )
    await page.setViewportSize({ width: 1280, height: 900 })
    await page.goto('/agents/' + agent.id + '/conversations/' + second.id)
    await composer.fill('E2E_ASK_USER_FRUIT')
    await expect(
      page.locator('form[data-moldy-thread-composer] button[type="submit"]').last(),
    ).toBeEnabled()
    await composer.press('Enter')
    const card = page.locator('[data-tool-ui-id]').filter({ hasText: '🍎 사과' })
    const apple = card.getByRole('option', { name: /사과/ })
    await expect(apple).toBeEnabled({ timeout: 35_000 })
    await setLimit('0')
    await apple.press('Space')
    await card.getByRole('button', { name: /선택 확인|Confirm/ }).click()
    const recovery = page.getByRole('status').filter({ hasText: '주간 한도 소진' })
    await expect(recovery).toContainText('관리자가 한도를 변경하면', { timeout: 35_000 })
    await expect(page.getByText('E2E ask_user fruit selection received.')).toHaveCount(0)
    await page.reload()
    await expect(recovery).toContainText('관리자가 한도를 변경하면')
  } finally {
    await context.close()
  }
})
