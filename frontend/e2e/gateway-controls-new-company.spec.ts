import { API_BASE, apiGetJson, expect, loginApi, test } from './fixtures'
import { gateChoice, settingsPath, waitForApp } from './helpers/gateway-controls'
import { createReviewChat, withNewCompany } from './helpers/gateway-controls-reviews'
import { sendMessageForRun, waitForRunStatus } from './langgraph-v3-helpers'

test.beforeEach(() => {
  if (process.env.E2E_PROTECTED_HTTPS !== '1') {
    throw new Error('Use the protected scripted-full installation to create a new company.')
  }
})

test('a new company observes the first message and answer without changing what users read', async ({
  page,
}) => {
  test.setTimeout(150_000)
  const request = page.request
  const headers = await loginApi(request)
  const get = (path: string) => apiGetJson(request, API_BASE + path)
  await withNewCompany(request, headers, async (company, agentId) => {
    expect(await get(company + '/guardrails/conversation-gate')).toMatchObject({
      configured: { web_mode: 'observe', display_restriction: 'none' },
      effective: { web_ingress: 'observe', web_output: 'observe' },
    })
    const summary = company + '/conversation-gate/summary'
    expect(await get(summary)).toMatchObject({
      items: [],
      confirmed_count: 0,
      incorrect_count: 0,
      review_required: true,
      can_enforce: false,
    })
    const id = await createReviewChat(request, headers, agentId, '첫 회의 자료')
    const input = 'briefing@example.invalid'
    const output = 'fixture.output@example.invalid'
    await page.goto('/agents/' + agentId + '/conversations/' + id)
    const run = await sendMessageForRun(page, id, 'E2E_CONVERSATION_GATE 발표 담당 연락처 ' + input)
    await waitForRunStatus(request, id, run, 'completed')
    await expect(page.locator('[data-moldy-message-role="assistant"]')).toContainText(
      'Gate stream complete.',
      waitForApp,
    )
    await page.reload()
    await expect(page.locator('[data-moldy-message-role="user"]')).toContainText(input, waitForApp)
    await expect(page.locator('[data-moldy-message-role="assistant"]')).toContainText(
      output,
      waitForApp,
    )
    const data = await get(summary)
    expect(data).toMatchObject({
      items: expect.arrayContaining([
        expect.objectContaining({ entity: 'EMAIL', inputs: 1, outputs: 1 }),
      ]),
      confirmed_count: 0,
      incorrect_count: 0,
      can_enforce: false,
    })
    expect(JSON.stringify(data)).not.toContain(input)
    expect(JSON.stringify(data)).not.toContain(output)
    await page.goto(settingsPath)
    await expect(gateChoice(page, '진입 검사', '관찰')).toHaveAttribute(
      'aria-pressed',
      'true',
      waitForApp,
    )
    await expect(gateChoice(page, '진입 검사', '강제 적용')).toBeDisabled(waitForApp)
    await expect(page.getByText('확인 0건 · 틀림 0건 (—)')).toBeVisible(waitForApp)
  })
})

test('the default minimum policy removes a dummy secret from history and accepts a clean follow-up', async ({
  page,
}) => {
  test.setTimeout(150_000)
  const request = page.request
  const headers = await loginApi(request)
  await withNewCompany(request, headers, async (company, agentId) => {
    const policy = await apiGetJson(request, API_BASE + company + '/guardrails')
    expect(policy).toMatchObject({
      saved: false,
      mode: 'default',
      default_template: 'builtin:kr-minimum',
    })
    const id = await createReviewChat(request, headers, agentId, '연결 설정 확인')
    const path = API_BASE + '/api/conversations/' + id
    const marker = 'demo-1234'
    const assistant = page.locator('[data-moldy-message-role="assistant"]')
    const user = page.locator('[data-moldy-message-role="user"]')
    await page.goto('/agents/' + agentId + '/conversations/' + id)
    const blocked = await sendMessageForRun(page, id, 'API 키: ' + marker)
    await waitForRunStatus(request, id, blocked, 'completed')
    await expect(assistant).toContainText('모델에 보내지 않았습니다', waitForApp)
    await expect(assistant).toContainText('비밀값이')
    await expect(assistant).toContainText('kr-minimum')
    await page.reload()
    await expect(assistant).toContainText('모델에 보내지 않았습니다', waitForApp)
    await expect(user).toContainText('[비밀값]', waitForApp)
    await expect(user).not.toContainText(marker)
    const saved = JSON.stringify(await apiGetJson(request, path + '/messages'))
    expect(saved).toContain('[비밀값]')
    expect(saved).not.toContain(marker)
    const clean = await sendMessageForRun(page, id, 'API 키 변경 방법을 설명해 주세요.')
    await waitForRunStatus(request, id, clean, 'completed')
    await expect(assistant.last()).toContainText(
      'E2E scripted document model is ready.',
      waitForApp,
    )
    await page.reload()
    await expect(assistant.last()).toContainText(
      'E2E scripted document model is ready.',
      waitForApp,
    )
    await expect(assistant.first()).toContainText('모델에 보내지 않았습니다')
    expect(JSON.stringify(await apiGetJson(request, path + '/messages'))).not.toContain(marker)
  })
})
