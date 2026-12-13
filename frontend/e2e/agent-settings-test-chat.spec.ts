import { API_BASE, apiDeleteOk, apiGetJson, expect, test } from './fixtures'
import { acceptedPhysicalRun, readAgUiAcceptance, readAgUiRunInput } from './helpers/ag-ui-run-receipt'
import { agUiRunsRoute } from './helpers/ag-ui-stream-acceptance'
import { sendMessage, setupLangGraphV3Agent, waitForRunStatus } from './langgraph-v3-helpers'

test('tests the saved agent in a private AG-UI conversation and resumes approval', async ({
  page,
  request,
}) => {
  const { parentAgentId, childAgentId, csrfHeaders } = await setupLangGraphV3Agent(request)
  const endpoint = `/api/agents/${parentAgentId}/conversations/settings-test`
  const runs: string[] = []
  const chatCommands: string[] = []
  let createdConversation = ''
  page.on('request', (req) => {
    if (new URL(req.url()).pathname === endpoint) runs.push(req.url())
    if (createdConversation) {
      const input = readAgUiRunInput(req, createdConversation)
      if (input) chatCommands.push(input.runId)
    }
  })
  try {
    await page.goto(`/agents/${parentAgentId}/settings`)
    const testTab = page.getByRole('tab', { name: '테스트', exact: true })
    await expect(testTab).toBeVisible()
    expect(runs).toHaveLength(0)
    const [created] = await Promise.all([
      page.waitForResponse(
        (response) =>
          response.request().method() === 'POST' && new URL(response.url()).pathname === endpoint,
      ),
      testTab.click(),
    ])
    expect(created.status()).toBe(201)
    const conversation = await created.json()
    expect(conversation.agent_id).toBe(parentAgentId)
    expect(conversation.id).toEqual(expect.any(String))
    createdConversation = conversation.id

    await page.getByRole('button', { name: '파일 목록', exact: true }).click()
    const rail = page.locator('[data-slot="chat-right-rail-frame"]:visible')
    await expect(rail).toBeVisible()
    await rail.getByRole('button', { name: 'Close panel', exact: true }).click()
    await expect(rail).toHaveCount(0)

    const prompt = 'E2E_HITL_APPROVAL'
    const [submitted] = await Promise.all([
      page.waitForResponse((response) => !!readAgUiRunInput(response.request(), conversation.id)),
      sendMessage(page, prompt),
    ])
    expect(submitted.ok()).toBeTruthy()
    const approve = page.getByTestId('approval-approve-button').last()
    await expect(approve).toBeVisible({ timeout: 30_000 })
    const [resumed] = await Promise.all([
      page.waitForResponse(
        (response) => !!readAgUiRunInput(response.request(), conversation.id)?.resume?.length,
      ),
      approve.click(),
    ])
    expect(resumed.ok()).toBeTruthy()
    const resumedRunId = await acceptedPhysicalRun(request, resumed)
    await waitForRunStatus(request, conversation.id, resumedRunId, 'completed')
    await expect(approve).toHaveCount(0)

    const [history] = await Promise.all([
      page.waitForResponse((response) => {
        const pathname = new URL(response.url()).pathname
        const chat = `/api/conversations/${conversation.id}/ag-ui`
        return pathname === `${chat}/snapshot` || pathname === `${chat}/history-page`
      }),
      (async () => {
        await page.reload()
        await testTab.click()
      })(),
    ])
    expect(history.ok()).toBe(true)
    const restoredChat = page.getByRole('tabpanel', { name: '테스트', exact: true })
    await expect(restoredChat.getByText(prompt, { exact: true })).toHaveCount(1)
    await expect(approve).toHaveCount(0)
    expect(chatCommands).toHaveLength(2)
    expect(new Set(chatCommands).size).toBe(2)

    const ordinary = await apiGetJson(
      request,
      `${API_BASE}/api/agents/${parentAgentId}/conversations`,
    )
    expect(ordinary).not.toContainEqual(expect.objectContaining({ id: conversation.id }))
    const exported = await request.get(
      `${API_BASE}/api/conversations/${conversation.id}/messages?view=export`,
    )
    expect(exported.status()).toBe(404)
  } finally {
    if (createdConversation)
      await apiDeleteOk(
        request,
        `${API_BASE}/api/conversations/${createdConversation}`,
        csrfHeaders,
      )
    await apiDeleteOk(request, `${API_BASE}/api/agents/${parentAgentId}`, csrfHeaders)
    await apiDeleteOk(request, `${API_BASE}/api/agents/${childAgentId}`, csrfHeaders)
  }
})

test('queues Enter in settings test when the user prefers steer', async ({ page, request }) => {
  const { parentAgentId, childAgentId, csrfHeaders } = await setupLangGraphV3Agent(request)
  const gate = Promise.withResolvers<void>()
  const commands: unknown[] = []
  try {
    await page.route('**/api/me/settings', async (route) => {
      const response = await route.fetch()
      const body = await response.json()
      const enter = body.settings.find((row: { key: string }) => row.key === 'chat.running_enter')
      expect(enter).toBeDefined()
      enter.value = 'steer'
      await route.fulfill({ response, json: body })
    })
    await page.goto(`/agents/${parentAgentId}/settings`)
    await page.getByRole('tab', { name: '테스트', exact: true }).click()
    const panel = page.getByRole('tabpanel', { name: '테스트', exact: true })
    const input = panel.locator('textarea[data-moldy-composer-input]')
    await page.route(agUiRunsRoute(), async (route) => {
      if (route.request().method() !== 'POST') return route.continue()
      commands.push(route.request().postDataJSON())
      if (commands.length > 1) return route.continue()
      const response = await route.fetch()
      await gate.promise
      await route.fulfill({ response })
    })
    await input.fill('E2E_SLOW_STREAM')
    await panel.getByRole('button', { name: '전송', exact: true }).click()
    await expect.poll(() => commands.length).toBe(1)
    await input.fill('다음 차례로 보낼 요청')
    await expect(panel.getByRole('button', { name: '다음 요청으로 대기' })).toBeEnabled()
    const [queued] = await Promise.all([
      page.waitForResponse((response) => !!readAgUiRunInput(response.request())),
      input.press('Enter'),
    ])
    const receipt = await readAgUiAcceptance(queued)
    expect(receipt.queue?.inputId).toBeTruthy()
    await expect(input).toHaveValue('')
    expect(commands).toHaveLength(2)
    expect(commands[1]).toMatchObject({ forwardedProps: { moldy: { strategy: 'enqueue' } } })
    await expect(panel.getByRole('button', { name: '중단하고 새로 시작' })).toHaveCount(0)
  } finally {
    gate.resolve()
    await page.unrouteAll({ behavior: 'wait' })
    await page.close()
    await apiDeleteOk(request, `${API_BASE}/api/agents/${parentAgentId}`, csrfHeaders)
    await apiDeleteOk(request, `${API_BASE}/api/agents/${childAgentId}`, csrfHeaders)
  }
})
