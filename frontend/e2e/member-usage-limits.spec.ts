import { readFile } from 'node:fs/promises'
import { execFileSync } from 'node:child_process'
import path from 'node:path'
import { test, expect } from '@playwright/test'
import { z } from 'zod'
import { API_BASE, apiGetJson, apiPostJson, dismissWelcomeDialogs, loginApi } from './fixtures'
import { registerOrgMember } from './helpers/member-session'
import { scriptedModelId } from './captures/_capture-helpers'

test.use({ timezoneId: 'Asia/Seoul', locale: 'ko-KR' })

const resource = z.object({ id: z.string().uuid() })
const memberships = z.array(resource.extend({ is_active: z.boolean() }))

function seedPostings(
  member: string,
  org: string,
  agent: string,
  day: string,
  count: string,
  cost: string,
) {
  const backend = process.env.MOLDY_BACKEND_SOURCE_ROOT ?? path.resolve('../backend')
  execFileSync(process.env.MOLDY_GATE_PYTHON ?? path.join(backend, '.venv/bin/python'), [
    path.resolve('e2e/helpers/member-usage-postings.py'),
    member,
    org,
    agent,
    day,
    count,
    cost,
  ])
}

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
    hasTouch: true,
  })
  try {
    const page = await context.newPage()
    await dismissWelcomeDialogs(page)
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
    const adminBrowser = await browser.newContext({ baseURL, locale: 'ko-KR' })
    try {
      await loginApi(adminBrowser.request)
      const adminPage = await adminBrowser.newPage()
      await dismissWelcomeDialogs(adminPage)
      const { email } = z
        .object({ email: z.string() })
        .parse(await apiGetJson(page.request, API_BASE + '/api/auth/me'))
      await adminPage.goto('/settings/organization/members')
      const row = adminPage.getByRole('row').filter({ hasText: email })
      await expect(adminPage.getByRole('table')).toBeVisible()
      const next = adminPage.getByRole('button', { name: '다음', exact: true })
      while (!(await row.count()) && (await next.isEnabled())) {
        const first = adminPage.getByRole('row').nth(1)
        const prior = await first.innerText()
        await next.click()
        await expect(first).not.toHaveText(prior)
      }
      await row.getByRole('button', { name: '사용 한도' }).click()
      const editor = adminPage.getByRole('dialog')
      for (const [period, amount] of [
        ['주간', '20'],
        ['월간', '50'],
      ]) {
        const label = '개인 ' + period + ' 한도'
        await editor.getByRole('checkbox', { name: label, exact: true }).check()
        await editor.getByLabel(label + ' 금액(USD)').fill(amount)
      }
      await editor.getByRole('button', { name: '저장', exact: true }).click()
      await expect(editor).toBeHidden()
    } finally {
      await adminBrowser.close()
    }
    const today = new Date().toISOString().slice(0, 10)
    seedPostings(member.user.id, org.id, agent.id, today, '25', '12.50')
    await page.goto('/agents/' + agent.id + '/conversations/' + conversation.id)
    const ring = page.getByRole('button', { name: /컨텍스트와 사용 한도 열기/ })
    let releaseFailure = () => {}
    const waitForFailure = new Promise<void>((resolve) => {
      releaseFailure = resolve
    })
    await page.route(
      '**/api/me/usage-limits',
      async (route) => {
        await waitForFailure
        await route.fulfill({ status: 503, json: { error: { code: 'test_unavailable' } } })
      },
      { times: 1 },
    )
    await ring.focus()
    await page.keyboard.press('Enter')
    const dialog = page.getByRole('dialog')
    try {
      await expect(dialog.getByLabel('사용량 조회 중')).toBeVisible()
      await expect(dialog.getByText('$0.00')).toHaveCount(0)
    } finally {
      releaseFailure()
    }
    await expect(dialog.getByRole('alert')).toContainText('사용량을 불러오지 못했어요')
    await dialog.getByRole('button', { name: '다시 조회' }).click()
    await expect(dialog.getByText('$7.50 남음')).toBeVisible()
    await expect(dialog.getByText('$37.50 남음')).toBeVisible()
    await page.screenshot({
      path: testInfo.outputPath('desktop-budget.png'),
      animations: 'disabled',
      style: 'nextjs-portal{display:none}',
    })
    await page.keyboard.press('Escape')
    await expect(ring).toBeFocused()
    await page.setViewportSize({ width: 390, height: 844 })
    await ring.click()
    const handle = dialog.getByRole('button', { name: '사용량 시트 크기 조절' })
    const link = dialog.getByRole('link', { name: '설정에서 사용량 보기' })
    await expect(handle).toHaveAttribute('aria-expanded', 'false')
    await expect(link).toHaveCount(0)
    const touch = await context.newCDPSession(page)
    async function drag(delta: number) {
      const box = await handle.boundingBox()
      if (!box) throw new Error('Missing budget sheet handle')
      const x = box.x + box.width / 2,
        y = box.y + box.height / 2
      await touch.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x, y }] })
      await touch.send('Input.dispatchTouchEvent', {
        type: 'touchMove',
        touchPoints: [{ x, y: y + delta }],
      })
      await touch.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] })
    }
    await drag(-64)
    await expect(link).toBeVisible()
    await page.screenshot({
      path: testInfo.outputPath('mobile-budget.png'),
      animations: 'disabled',
      style: 'nextjs-portal{display:none}',
    })
    await drag(64)
    await expect(link).toHaveCount(0)
    await touch.detach()
    await page.keyboard.press('Escape')
    await expect(ring).toBeFocused()
    await ring.press('Space')
    await expect(handle).toHaveAttribute('aria-expanded', 'false')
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
      style: 'nextjs-portal{display:none}',
    })
    await setLimit('19')
    const focusRead = page.waitForResponse(
      (r) => r.url().endsWith('/api/me/usage-limits') && r.ok(),
    )
    await page.evaluate(() => window.dispatchEvent(new Event('visibilitychange')))
    await focusRead
    await expect(page.getByText('$6.50 남음')).toBeVisible()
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
    await setLimit('20')
    const largeModel = resource.parse(
      await apiPostJson(request, API_BASE + '/api/models', admin, {
        provider: 'e2e_scripted',
        model_name: 'member-context-' + Date.now(),
        display_name: '400K 컨텍스트',
        context_window: 400000,
        cost_per_input_token: 0,
        cost_per_output_token: 0,
        supports_function_calling: true,
        source: 'manual',
        is_visible: true,
      }),
    )
    const largeAgent = resource.parse(
      await apiPostJson(page.request, API_BASE + '/api/agents', csrf, {
        name: '컨텍스트 확인',
        system_prompt: '짧게 대답해 주세요.',
        model_id: largeModel.id,
      }),
    )
    const chat = resource.parse(
      await apiPostJson(
        page.request,
        API_BASE + '/api/agents/' + largeAgent.id + '/conversations',
        csrf,
        { title: '컨텍스트 확인' },
      ),
    )
    await page.goto('/agents/' + largeAgent.id + '/conversations/' + chat.id)
    await composer.fill('E2E_MEMBER_CONTEXT_USAGE')
    await composer.press('Enter')
    const measuredRing = page.getByRole('button', { name: /96,000.*400,000.*24%/ })
    await expect(measuredRing).toBeVisible({ timeout: 35_000 })
    await measuredRing.click()
    await expect(dialog.getByText('$7.50 남음')).toBeVisible()
    await page.screenshot({
      path: testInfo.outputPath('context-24-percent.png'),
      animations: 'disabled',
      style: 'nextjs-portal{display:none}',
    })
  } finally {
    await context.close()
  }
})

test('조직을 전환하면 세 조회 축의 목록·차트·CSV가 함께 전환된다', async ({
  browser,
  request,
  baseURL,
}, testInfo) => {
  test.setTimeout(180_000)
  const admin = await loginApi(request)
  const context = await browser.newContext({ baseURL, timezoneId: 'Asia/Seoul', locale: 'ko-KR' })
  try {
    const page = await context.newPage()
    await dismissWelcomeDialogs(page)
    const member = await registerOrgMember(page, request, admin)
    const csrf = { 'X-CSRF-Token': member.csrf_token }
    const orgA = z
      .array(resource.extend({ tenant_id: z.string(), is_active: z.boolean() }))
      .parse(await apiGetJson(request, API_BASE + '/api/me/organizations'))
      .find((o) => o.is_active)
    if (!orgA) throw new Error('Missing active test organization')
    const name = '사용량 비교 ' + Date.now()
    const orgB = z
      .object({ organization: resource })
      .parse(
        await apiPostJson(
          request,
          API_BASE + '/api/tenants/' + orgA.tenant_id + '/organizations',
          admin,
          { name, administrator: { user_id: member.user.id } },
        ),
      ).organization
    const switchTo = (id: string) =>
      apiPostJson(page.request, API_BASE + '/api/me/active-org', csrf, { org_id: id })
    const today = new Date().toISOString().slice(0, 10)
    const start = today.slice(0, 8) + '01'
    const prior = new Date(Date.parse(start + 'T00:00:00Z') - 86400000).toISOString().slice(0, 10)
    const modelA = await scriptedModelId(request)
    const modelB = resource.parse(
      await apiPostJson(request, API_BASE + '/api/models', admin, {
        provider: 'e2e_scripted',
        model_name: 'usage-' + Date.now(),
        display_name: '사용량 비교 모델',
        context_window: 400000,
        source: 'manual',
        is_visible: true,
        supports_function_calling: true,
      }),
    ).id
    async function agent(id: string, model: string, label: string) {
      await switchTo(id)
      return resource.parse(
        await apiPostJson(page.request, API_BASE + '/api/agents', csrf, {
          name: label,
          system_prompt: '짧게 대답해 주세요.',
          model_id: model,
        }),
      ).id
    }
    const agentB = await agent(orgB.id, modelB, '조직 B 전용')
    seedPostings(member.user.id, orgB.id, agentB, today, '1', '9')
    const agentA = await agent(orgA.id, modelA, '조직 A 전용')
    seedPostings(member.user.id, orgA.id, agentA, today, '25', '12.50')
    seedPostings(member.user.id, orgA.id, agentA, prior, '1', '1')
    const csvButton = page.getByTestId('usage-csv-download')
    const rows = z.array(z.object({ total_cost_usd: z.number(), target_id: z.string().nullish() }))
    async function compare(
      axis: 'user' | 'agent' | 'model',
      group: 'date' | 'target',
      since: string,
      cost: number,
      expectedTarget: string,
    ) {
      const params = new URLSearchParams({
        from: since,
        to: today,
        target_kind: axis,
        group_by: group,
      })
      const expected = rows.parse(
        await apiGetJson(page.request, API_BASE + '/api/me/usage/daily?' + params),
      )
      expect(expected.reduce((sum, row) => sum + row.total_cost_usd, 0)).toBe(cost)
      if (group === 'target')
        expect(expected.every((row) => row.target_id === expectedTarget)).toBe(true)
      await page
        .getByTestId('target-kind-tabs')
        .getByRole('tab', {
          name: { user: '사용자', agent: '에이전트', model: '모델' }[axis],
          exact: true,
        })
        .click()
      await page
        .getByTestId('group-by-tabs')
        .getByRole('tab', { name: group === 'date' ? '날짜' : '대상', exact: true })
        .click()
      const table = page.getByRole('table')
      await expect(table.locator('tbody tr')).toHaveCount(expected.length)
      await expect(table.locator('tbody tr').first()).toContainText('$')
      const chartValues =
        group === 'date'
          ? page.getByTestId('spend-line-point').locator('title')
          : page.getByTestId('spend-bar-row').locator('span:last-child')
      await expect(chartValues).toHaveCount(expected.length)
      const amounts = (await chartValues.allTextContents()).map((s) =>
        Number(s.slice(s.lastIndexOf('$') + 1)),
      )
      expect(amounts.reduce((sum, n) => sum + n, 0)).toBe(cost)
      const capture = page.waitForEvent('download')
      await csvButton.click()
      const download = await capture
      const dest = testInfo.outputPath(axis + '-' + group + '-' + since + '-' + cost + '.csv')
      await download.saveAs(dest)
      const lines = (await readFile(dest, 'utf8')).trim().split('\n').slice(1)
      expect(lines.map((row) => Number(row.split(',').at(-2)))).toEqual(
        expected.map((r) => r.total_cost_usd),
      )
      if (group === 'target')
        expect(lines.every((row) => row.split(',')[1] === expectedTarget)).toBe(true)
      expect(
        (await table.locator('tbody tr td:last-child').allTextContents()).map((s) =>
          Number(s.replace('$', '')),
        ),
      ).toEqual(expected.map((r) => r.total_cost_usd))
    }
    async function range(from: string) {
      const custom = page.getByTestId('custom-from')
      if (!(await custom.isVisible())) {
        await page.getByTestId('range-preset-select').click()
        await page.getByRole('option', { name: '사용자 지정' }).click()
      }
      await custom.fill(from)
      await page.getByTestId('custom-to').fill(today)
    }
    await page.goto('/settings/usage')
    for (const [since, cost] of [
      [start, 12.5],
      [prior, 13.5],
    ] as const) {
      await range(since)
      for (const axis of ['user', 'agent', 'model'] as const) {
        for (const group of ['date', 'target'] as const) {
          await compare(
            axis,
            group,
            since,
            cost,
            { user: member.user.id, agent: agentA, model: modelA }[axis],
          )
          for (const v of ['$12.50', '625,000', '25', '$0.50'])
            await expect(page.getByText(v, { exact: true }).first()).toBeVisible()
        }
      }
    }
    const legacy = rows.parse(
      await apiGetJson(
        page.request,
        API_BASE +
          '/api/usage/daily?' +
          new URLSearchParams({ from: start, to: today, target_kind: 'user', group_by: 'date' }),
      ),
    )
    expect(legacy.reduce((sum, row) => sum + row.total_cost_usd, 0)).toBe(21.5)
    let release = () => {}
    const hold = new Promise<void>((resolve) => {
      release = resolve
    })
    const pattern = '**/api/me/usage/daily?**'
    await page.route(pattern, async (route) => {
      await hold
      await route.continue()
    })
    try {
      await page.getByTestId('organization-switcher-trigger').click()
      await page.getByRole('menuitem', { name: new RegExp(name) }).click()
      await expect(
        page.locator('section.moldy-card').filter({ hasText: '이번 달 비용' }),
      ).toHaveText(/이번 달 비용\$9\.00/)
      await expect(page.getByRole('table')).toHaveCount(0)
      await expect(csvButton).toBeDisabled()
    } finally {
      release()
    }
    await expect(csvButton).toBeEnabled()
    await page.unrouteAll({ behavior: 'wait' })
    await expect(page.getByText('설정된 한도 없음')).toBeVisible()
    await range(start)
    for (const axis of ['user', 'agent', 'model'] as const) {
      for (const group of ['date', 'target'] as const) {
        await compare(
          axis,
          group,
          start,
          9,
          { user: member.user.id, agent: agentB, model: modelB }[axis],
        )
      }
    }
  } finally {
    await context.close()
  }
})

test('실제 모델 호출의 정산·잔액·세 조회 축·CSV와 다음 요청 거절이 일치한다', async ({
  browser,
  request,
  baseURL,
}, testInfo) => {
  const admin = await loginApi(request)
  const context = await browser.newContext({ baseURL, timezoneId: 'Asia/Seoul', locale: 'ko-KR' })
  try {
    const page = await context.newPage()
    await dismissWelcomeDialogs(page)
    const member = await registerOrgMember(page, request, admin)
    const csrf = { 'X-CSRF-Token': member.csrf_token }
    const org = memberships
      .parse(await apiGetJson(request, API_BASE + '/api/me/organizations'))
      .find((o) => o.is_active)
    if (!org) throw new Error('Missing active test organization')
    await apiPostJson(page.request, API_BASE + '/api/me/active-org', csrf, { org_id: org.id })
    const model = resource.parse(
      await apiPostJson(request, API_BASE + '/api/models', admin, {
        provider: 'e2e_scripted',
        model_name: 'priced-member-' + Date.now(),
        display_name: '정산 확인',
        context_window: 400000,
        cost_per_input_token: 0.00001,
        cost_per_output_token: 0.005,
        supports_function_calling: true,
        source: 'manual',
        is_visible: true,
      }),
    )
    const agent = resource.parse(
      await apiPostJson(page.request, API_BASE + '/api/agents', csrf, {
        name: '정산 확인',
        system_prompt: '짧게 대답해 주세요.',
        model_id: model.id,
      }),
    )
    const chat = resource.parse(
      await apiPostJson(
        page.request,
        API_BASE + '/api/agents/' + agent.id + '/conversations',
        csrf,
        { title: '정산' },
      ),
    )
    const url =
      API_BASE +
      '/api/usage-limits?' +
      new URLSearchParams({ scope: 'user', id: member.user.id, org_id: org.id })
    const saved = await request.get(url)
    const limit = await request.put(url, {
      headers: { ...admin, 'If-Match': saved.headers().etag },
      data: { weekly_spend_limit: '1', monthly_spend_limit: '5' },
    })
    expect(limit.status(), await limit.text()).toBe(200)
    const path = '/agents/' + agent.id + '/conversations/' + chat.id
    await page.goto(path)
    const composer = page.locator('textarea[data-moldy-composer-input="true"]:visible')
    await composer.fill('E2E_MEMBER_CONTEXT_USAGE')
    await composer.press('Enter')
    await expect(page.getByText('컨텍스트 사용량 확인을 마쳤습니다.').first()).toBeVisible()
    // 96,000 × 0.00001 + 8 × 0.005 = 1 USD.
    const budget = z.object({
      available_amount: z.coerce.number(),
      is_blocked: z.boolean(),
      month_totals: z.object({
        request_count: z.number(),
        total_tokens: z.number(),
        cost_usd: z.coerce.number(),
      }),
    })
    const read = async () =>
      budget.parse(await apiGetJson(page.request, API_BASE + '/api/me/usage-limits'))
    const expected = {
      available_amount: 0,
      is_blocked: true,
      month_totals: { request_count: 1, total_tokens: 96008, cost_usd: 1 },
    }
    await expect.poll(read).toEqual(expected)
    const expires = Date.now() + 10_000
    await page.goto('/settings/usage')
    for (const [axis, label] of [
      ['user', '사용자'],
      ['agent', '에이전트'],
      ['model', '모델'],
    ]) {
      const query = new URLSearchParams({ target_kind: axis, group_by: 'date' })
      expect(
        await apiGetJson(page.request, API_BASE + '/api/me/usage/daily?' + query),
      ).toMatchObject([
        { total_cost_usd: 1, request_count: 1, total_tokens_in: 96000, total_tokens_out: 8 },
      ])
      await page
        .getByTestId('target-kind-tabs')
        .getByRole('tab', { name: label, exact: true })
        .click()
      await expect(page.getByTestId('spend-line-point').locator('title')).toContainText('$1.00')
      const capture = page.waitForEvent('download')
      await page.getByTestId('usage-csv-download').click()
      const file = testInfo.outputPath('settled-' + axis + '.csv')
      await (await capture).saveAs(file)
      const rows = (await readFile(file, 'utf8')).trim().split('\n').slice(1)
      expect(rows.map((row) => Number(row.split(',').at(-2)))).toEqual([1])
    }
    // The admission cache can retain a below-80% snapshot for ten seconds.
    await page.goto(path)
    await new Promise((resolve) => setTimeout(resolve, Math.max(0, expires - Date.now())))
    await composer.fill('정산 후 추가 요청')
    const rejected = page.waitForResponse(
      (r) => r.request().method() === 'POST' && r.url().includes(chat.id) && r.status() === 429,
    )
    await composer.press('Enter')
    expect((await (await rejected).json()).error).toMatchObject({
      code: 'quota_exceeded',
      details: { scope: 'user', blocking_reasons: ['week'] },
    })
    expect(await read()).toEqual(expected)
  } finally {
    await context.close()
  }
})
