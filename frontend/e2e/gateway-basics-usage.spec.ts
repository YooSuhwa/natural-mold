import { readFile } from 'node:fs/promises'
import { z } from 'zod'

import {
  API_BASE,
  apiGetJson,
  apiJson,
  apiPostJson,
  dismissWelcomeDialogs,
  expect,
  loginApi,
  test,
} from './fixtures'
import { ready, requireScriptedStack } from './helpers/gateway-basics'
import { registerOrgMember } from './helpers/member-session'
import { scriptedModelId } from './helpers/scripted-model'

const prices = z.object({
  cost_per_input_token: z.coerce.number().nullable(),
  cost_per_output_token: z.coerce.number().nullable(),
})

test('워크플로 AI 편집 비용은 입력과 출력 단가를 반영하고 다시 열어도 한 번만 집계한다', async ({
  browser,
  request,
  baseURL,
}, testInfo) => {
  test.setTimeout(150_000)
  requireScriptedStack()
  const admin = await loginApi(request)
  const url = API_BASE + '/api/models/' + (await scriptedModelId(request))
  const original = prices.parse(await apiGetJson(request, url))
  const setPrices = async (data: z.infer<typeof prices>) => {
    const response = await request.patch(url, { headers: admin, data })
    expect(prices.parse(await apiJson(response, 'set scripted token prices'))).toEqual(data)
  }
  const context = await browser.newContext({ baseURL, locale: 'ko-KR', timezoneId: 'UTC' })
  try {
    const page = await context.newPage()
    await dismissWelcomeDialogs(page)
    const member = await registerOrgMember(page, request, admin)
    const org = z
      .array(z.object({ id: z.string().uuid(), is_active: z.boolean() }))
      .parse(await apiGetJson(request, API_BASE + '/api/me/organizations'))
      .find((item) => item.is_active)
    if (!org) throw new Error('Missing active E2E organization')
    await apiPostJson(
      page.request,
      API_BASE + '/api/me/active-org',
      { 'X-CSRF-Token': member.csrf_token },
      { org_id: org.id },
    )
    await setPrices({ cost_per_input_token: 0.01, cost_per_output_token: 0.02 })
    const usage = () =>
      apiGetJson(page.request, API_BASE + '/api/me/usage/daily?target_kind=user&group_by=date')
    expect(await usage()).toEqual([])
    await page.goto('/workflows')
    await page.getByRole('button', { name: '새 워크플로', exact: true }).click()
    const dialog = page.getByRole('dialog')
    await dialog.getByLabel('이름').fill('편집 비용 확인')
    await dialog.getByRole('button', { name: '만들기', exact: true }).click()
    await expect(page).toHaveURL(/\/workflows\/[\da-f-]{36}$/, ready)
    await page.getByRole('tab', { name: 'AI' }).click()
    await page.getByLabel('AI에게 요청').fill('E2E_WORKFLOW_ASK 흐름 하나 만들어 줘')
    await page.getByRole('button', { name: '보내기', exact: true }).click()
    const answer = page
      .getByRole('region', { name: 'AI와 나눈 대화' })
      .getByText('어떤 자료를 다루는 흐름인가요?')
    await expect(answer).toBeVisible(ready)
    const expected = [
      { total_tokens_in: 17, total_tokens_out: 5, total_cost_usd: 0.27, request_count: 1 },
    ]
    await expect.poll(usage, ready).toMatchObject(expected)
    const monthly = async () =>
      z
        .object({
          month_totals: z.object({
            request_count: z.number(),
            total_tokens: z.number(),
            cost_usd: z.coerce.number(),
          }),
        })
        .parse(await apiGetJson(page.request, API_BASE + '/api/me/usage-limits')).month_totals
    const bill = { request_count: 1, total_tokens: 22, cost_usd: 0.27 }
    await expect.poll(monthly, ready).toEqual(bill)
    await page.reload()
    await page.getByRole('tab', { name: 'AI' }).click()
    await expect(answer).toBeVisible(ready)
    await page.goto('/settings/usage')
    await expect(page.locator('section.moldy-card').filter({ hasText: '이번 달 비용' })).toHaveText(
      /이번 달 비용\$0\.27/,
      ready,
    )
    const row = page.getByRole('table').locator('tbody tr')
    await expect(row).toContainText('$0.2700', ready)
    await expect(page.getByTestId('spend-line-point').locator('title')).toContainText(
      '$0.2700',
      ready,
    )
    const [download] = await Promise.all([
      page.waitForEvent('download'),
      page.getByTestId('usage-csv-download').click(),
    ])
    const file = testInfo.outputPath('workflow-edit.csv')
    await download.saveAs(file)
    const body = (await readFile(file, 'utf8')).trim().split('\n').slice(1)
    expect(body.map((entry) => entry.split(',').slice(-4).map(Number))).toEqual([[17, 5, 0.27, 1]])
    expect(await usage()).toMatchObject(expected)
    expect(await monthly()).toEqual(bill)
  } finally {
    await context.close()
    await setPrices(original)
  }
})
