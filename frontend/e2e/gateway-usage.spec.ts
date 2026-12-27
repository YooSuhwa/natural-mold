import { z } from 'zod'
import { API_BASE, apiGetJson, apiPostJson, dismissWelcomeDialogs } from './fixtures'
import { readAgUiRunInput } from './helpers/ag-ui-run-receipt'
import { expect, memberOptions, test } from './helpers/gateway-usage'
import {
  expectStoredTurnReply,
  sendMessage,
  sendMessageForRun,
  waitForAcceptedRunStart,
  waitForRunStatus,
} from './langgraph-v3-helpers'

test.use(memberOptions)

test('월 한도에서 사용 중인 금액을 정산하고, 한도 소진과 증액 뒤 같은 대화에서 다시 보낸다', async ({
  page,
  member,
}) => {
  test.setTimeout(180_000)
  const chat = await member.chat()
  await member.setMonth('2')
  const summary = await page.context().newPage()
  await summary.goto('/settings/usage')
  const budget = summary.getByRole('region', { name: '이 조직에서 남은 내 예산' })
  await expect(budget).toContainText('$2.00 남음')
  await page.goto(chat.path)
  const first = '회의 안건을 정리해 주세요.'
  const answer = '두 가지 안건을 정리했습니다.'
  member.model.respondWith(answer)
  member.model.hold()
  const firstRun = await sendMessageForRun(page, chat.id, first)
  try {
    await expect.poll(() => member.model.received(first), { timeout: 30_000 }).toBe(true)
    await expect.poll(member.readBudget).toMatchObject({
      available_amount: 0.72,
      periods: [{ period: 'month', limit: 2, held: 1.28, used: 0, remaining: 0.72 }],
      month_totals: { request_count: 0, total_tokens: 0, cost_usd: 0 },
    })
    await summary.reload()
    await expect(budget).toContainText('사용 중 $1.28')
    await expect(budget).toContainText('$0.00 사용 / 한도 $2.00')
    await expect(budget).toContainText('$0.72 남음')
  } finally {
    member.model.release()
  }
  await waitForRunStatus(page.request, chat.id, firstRun, 'completed')
  await expectStoredTurnReply(page, page.request, chat.id, firstRun, answer)
  const settled = { request_count: 1, total_tokens: 44, cost_usd: 0.12 }
  await expect.poll(member.readBudget).toMatchObject({
    available_amount: 1.88,
    periods: [{ period: 'month', held: 0, used: 0.12, remaining: 1.88 }],
    month_totals: settled,
  })
  await summary.reload()
  await expect(budget).toContainText('$0.12 사용 / 한도 $2.00')
  await expect(budget).toContainText('$1.88 남음')
  await expect(budget).not.toContainText('사용 중 $1.28')
  await member.setMonth('0.12')
  await summary.reload()
  await expect(budget.getByRole('status')).toContainText('월간 한도 소진')
  const blocked = '한도를 소진한 뒤의 요청입니다.'
  const [denied] = await Promise.all([
    page.waitForResponse((response) => !!readAgUiRunInput(response.request(), chat.id)),
    sendMessage(page, blocked),
  ])
  expect(denied.status()).toBe(429)
  expect((await denied.json()).error).toMatchObject({
    code: 'quota_exceeded',
    details: { scope: 'user', blocking_reasons: ['month'] },
  })
  await expect(page.getByText(/월간 한도 소진/).first()).toBeVisible()
  expect(member.model.received(blocked)).toBe(false)
  expect(await member.readBudget()).toMatchObject({
    is_blocked: true,
    periods: [{ held: 0, used: 0.12, remaining: 0 }],
    month_totals: settled,
  })
  await member.setMonth('3')
  await page.reload()
  await expect(
    page.locator('[data-moldy-message-role="assistant"]').getByText(answer, { exact: true }),
  ).toBeVisible()
  const next = '수정한 회의 안건을 전달했습니다.'
  member.model.respondWith(next)
  const resumed = await sendMessageForRun(page, chat.id, '안건을 한 문장으로 줄여 주세요.')
  await waitForRunStatus(page.request, chat.id, resumed, 'completed')
  await page.reload()
  await expectStoredTurnReply(page, page.request, chat.id, resumed, next)
  await expect(
    page.locator('[data-moldy-message-role="user"]').filter({ hasText: blocked }),
  ).toHaveCount(0)
  await expect.poll(member.readBudget).toMatchObject({
    is_blocked: false,
    periods: [{ held: 0, used: 0.24, remaining: 2.76 }],
    month_totals: { request_count: 2, total_tokens: 88, cost_usd: 0.24 },
  })
  for (const axis of ['user', 'agent', 'model']) {
    const url = API_BASE + '/api/me/usage/daily?group_by=date&target_kind=' + axis
    expect(await apiGetJson(page.request, url)).toMatchObject([
      { request_count: 2, total_tokens_in: 64, total_tokens_out: 24, total_cost_usd: 0.24 },
    ])
  }
  await summary.reload()
  await expect(budget).toContainText('$0.24 사용 / 한도 $3.00')
  await expect(budget).toContainText('$2.76 남음')
})

test('잔액보다 큰 예상 비용을 전송 전에 거절하고 증액 후 첫 비용만 청구한다', async ({
  page,
  member,
}) => {
  test.setTimeout(120_000)
  const chat = await member.chat()
  await member.setMonth('1.27')
  await page.goto(chat.path)
  const blocked = '한도가 부족한 상태에서 요약해 주세요.'
  const runId = await sendMessageForRun(page, chat.id, blocked)
  await waitForRunStatus(page.request, chat.id, runId, 'failed')
  expect(
    await apiGetJson(page.request, API_BASE + '/api/conversations/' + chat.id + '/runs/' + runId),
  ).toMatchObject({ error_code: 'quota_exceeded' })
  expect(member.model.received(blocked)).toBe(false)
  expect(await member.readBudget()).toMatchObject({
    periods: [{ held: 0, used: 0, remaining: 1.27 }],
    month_totals: { request_count: 0, total_tokens: 0, cost_usd: 0 },
  })
  await member.setMonth('1.28')
  await page.reload()
  const answer = '예산을 확인하고 요약했습니다.'
  member.model.respondWith(answer)
  const nextRun = await sendMessageForRun(page, chat.id, '회의 안건을 다시 요약해 주세요.')
  await waitForRunStatus(page.request, chat.id, nextRun, 'completed')
  await expectStoredTurnReply(page, page.request, chat.id, nextRun, answer)
  await expect.poll(member.readBudget).toMatchObject({
    periods: [{ held: 0, used: 0.12, remaining: 1.16 }],
    month_totals: { request_count: 1, total_tokens: 44, cost_usd: 0.12 },
  })
})

for (const fault of [
  {
    status: 503,
    code: 'service_unavailable',
    message: 'Service unavailable',
    error: 'provider_temporarily_unavailable',
    notice: '일시적인 장애로 모델을 사용할 수 없어요.',
  },
  {
    status: 429,
    code: 'rate_limit_exceeded',
    message: 'Too many requests',
    error: 'provider_rate_limited',
    notice: '모델에 보낸 요청이 너무 많아요.',
  },
  {
    status: 429,
    code: 'insufficient_quota',
    message: 'Insufficient credit balance',
    error: 'provider_insufficient_balance',
    notice: '모델 제공사 계정의 잔액이 부족해요.',
  },
  {
    status: 404,
    code: 'model_not_found',
    message: 'Model has retired',
    error: 'provider_model_retired',
    notice: '선택한 모델을 더 이상 사용할 수 없어요.',
  },
  {
    status: 400,
    code: 'context_length_exceeded',
    message: 'Maximum context length exceeded',
    error: 'provider_context_exceeded',
    notice: '모델이 한 번에 읽을 수 있는 분량을 넘었어요.',
  },
]) {
  test(
    '실패한 대화에 사유가 남고 예약 금액이 돌아온다 — ' + fault.notice,
    async ({ page, member }) => {
      test.setTimeout(120_000)
      const chat = await member.chat()
      await member.setMonth('2')
      member.model.respondWith({ status: fault.status, code: fault.code, message: fault.message })
      await page.goto(chat.path)
      const prompt = '문서의 검토 의견을 정리해 주세요.'
      const run = await sendMessageForRun(page, chat.id, prompt)
      await waitForRunStatus(page.request, chat.id, run, 'failed')
      expect(member.model.received(prompt)).toBe(true)
      expect(
        await apiGetJson(page.request, API_BASE + '/api/conversations/' + chat.id + '/runs/' + run),
      ).toMatchObject({ error_code: fault.error })
      await expect(page.getByText(fault.notice, { exact: false }).first()).toBeVisible()
      await page.reload()
      await expect(page.getByText(fault.notice, { exact: false }).first()).toBeVisible()
      await expect.poll(member.readBudget).toMatchObject({
        is_blocked: false,
        periods: [{ held: 0, used: 0, remaining: 2 }],
        month_totals: { request_count: 0, total_tokens: 0, cost_usd: 0 },
      })
      const answer = '새 문서의 검토 의견을 정리했습니다.'
      member.model.respondWith(answer)
      const nextRun =
        fault.status === 503 || fault.code === 'rate_limit_exceeded'
          ? await waitForAcceptedRunStart(page, chat.id, () =>
              page.getByRole('button', { name: '다시 시도', exact: true }).click(),
            )
          : await sendMessageForRun(page, chat.id, '새 문서를 요약해 주세요.')
      expect(nextRun).not.toBe(run)
      await waitForRunStatus(page.request, chat.id, nextRun, 'completed')
      await expectStoredTurnReply(page, page.request, chat.id, nextRun, answer)
      await expect.poll(member.readBudget).toMatchObject({
        periods: [{ held: 0, used: 0.12, remaining: 1.88 }],
        month_totals: { request_count: 1, total_tokens: 44, cost_usd: 0.12 },
      })
    },
  )
}

test('자격 증명 확인, 모델 목록 조회, 연결 오류 후 재시험과 상태 점검에는 비용이 들지 않는다', async ({
  page,
  member,
  request,
  browser,
  baseURL,
}) => {
  test.setTimeout(150_000)
  await member.setMonth('1')
  const unbilled = {
    available_amount: 1,
    periods: [{ held: 0, used: 0, remaining: 1 }],
    month_totals: { request_count: 0, total_tokens: 0, cost_usd: 0 },
  }
  await page.goto('/settings/credentials')
  await page.getByText(member.displayName, { exact: true }).click()
  const path = '/api/credentials/' + member.credentialId
  const [verification] = await Promise.all([
    page.waitForResponse((response) => new URL(response.url()).pathname === path + '/test'),
    page.getByRole('dialog').getByRole('button', { name: '테스트', exact: true }).click(),
  ])
  expect(await verification.json()).toMatchObject({ success: true })
  expect(await member.post(path + '/discover-models', {})).toContainEqual(
    expect.objectContaining({ model_name: member.model.name, already_registered: true }),
  )
  expect(await member.readBudget()).toMatchObject(unbilled)
  member.model.respondWith({ status: 404, code: 'model_not_found', message: 'Model not found' })
  await page.goto('/settings/models')
  const search = page.getByPlaceholder('이름이나 모델 ID로 검색')
  await search.fill(member.displayName)
  await page.getByRole('button', { name: member.displayName + ' 테스트' }).click()
  await page.getByRole('dialog').getByRole('combobox', { name: 'LLM 자격증명' }).click()
  await page.getByRole('option', { name: member.displayName, exact: true }).click()
  await expect(page.getByTestId('connection-error')).toContainText('모델 없음')
  member.model.respondWith('pong')
  await page.getByRole('button', { name: '다시 시도', exact: true }).click()
  await expect(page.getByTestId('connection-success')).toContainText('pong')
  await page.keyboard.press('Escape')
  await page.getByRole('button', { name: member.displayName + ' 상태 확인' }).click()
  await expect(
    page.getByText('사용 가능한 LLM 자격증명이 없어요. 먼저 등록해 주세요.'),
  ).toBeVisible()
  const operatorKey = z.object({ id: z.uuid() }).parse(
    await apiPostJson(request, API_BASE + '/api/credentials', member.admin, {
      name: member.displayName + ' 상태 확인용',
      definition_key: 'openai_compatible',
      data: { api_key: member.model.apiKey, base_url: member.model.baseURL },
    }),
  )
  const linked = await request.patch(API_BASE + '/api/models/' + member.modelId, {
    headers: member.admin,
    data: { default_credential_id: operatorKey.id },
  })
  expect(linked.status()).toBe(200)
  const before = await member.readBudget(request)
  const operator = await browser.newContext({
    baseURL,
    locale: 'ko-KR',
    storageState: await request.storageState(),
  })
  try {
    const adminPage = await operator.newPage()
    await dismissWelcomeDialogs(adminPage)
    const keys = adminPage.waitForResponse((r) => new URL(r.url()).pathname === '/api/credentials')
    await adminPage.goto('/settings/models')
    await keys
    await adminPage.getByPlaceholder('이름이나 모델 ID로 검색').fill(member.displayName)
    const [probe] = await Promise.all([
      adminPage.waitForResponse((r) => new URL(r.url()).pathname === '/api/health/check'),
      adminPage.getByRole('button', { name: member.displayName + ' 상태 확인' }).click(),
    ])
    expect(await probe.json()).toMatchObject({ target_id: member.modelId, status: 'healthy' })
    expect(await member.readBudget(request)).toEqual(before)
  } finally {
    await operator.close()
  }
  await page.reload()
  await search.fill(member.displayName)
  const row = page.getByRole('row').filter({ hasText: member.displayName })
  await expect(row.getByText('정상', { exact: true })).toBeVisible()
  expect(await member.readBudget()).toMatchObject(unbilled)
})
