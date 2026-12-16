import { userMessageBubble } from './message-bubble'
import { API_BASE, apiDeleteOk, expect, test } from './fixtures'
import { savedMessages } from './helpers/ag-ui-cutover'
import { sendMessage, setupLangGraphV3Agent, waitForActiveRun, waitForRunStatus } from './langgraph-v3-helpers'

test.skip(process.env.PW_SKIP_BACKEND === '1', 'Requires the FastAPI backend')


test('reattaches one active AG-UI stream after reload and restores each message once', async ({
  page,
  request,
  errors,
}) => {
  const setup = await setupLangGraphV3Agent(request)
  const { conversationId, parentAgentId, csrfHeaders } = setup
  const prompt = 'E2E_SLOW_STREAM reconnect without duplicate messages'
  const answer = 'E2E slow stream completed after detached navigation.'
  const prefix = `/api/conversations/${conversationId}/ag-ui`
  try {
    await page.goto(`/agents/${parentAgentId}/conversations/${conversationId}`)
    const [submitted] = await Promise.all([
      page.waitForResponse(
        (response) =>
          response.request().method() === 'POST' &&
          new URL(response.url()).pathname === prefix + '/runs',
      ),
      sendMessage(page, prompt),
    ])
    expect(submitted.ok()).toBeTruthy()
    expect(await submitted.headerValue('content-type')).toContain('text/event-stream')
    const { runId, threadId } = submitted.request().postDataJSON()
    expect(threadId).toBe(conversationId)
    expect(runId).toEqual(expect.any(String))
    await expect(page.locator(`[data-moldy-run-spinner="${conversationId}"]`)).toBeVisible()
    await errors.expectReadyForReload(conversationId)
    const activeRun = await waitForActiveRun(request, conversationId)
    const [attached] = await Promise.all([
      page.waitForResponse((response) => {
        const url = new URL(response.url())
        return (
          response.ok() &&
          response.request().method() === 'GET' &&
          url.pathname === prefix + '/stream' &&
          url.searchParams.get('runId') === runId
        )
      }),
      page.reload(),
    ])
    expect(await attached.headerValue('content-type')).toContain('text/event-stream')
    await waitForRunStatus(request, conversationId, activeRun, 'completed')
    await expect(page.getByText(answer, { exact: true })).toHaveCount(1)
    await expect(userMessageBubble(page, prompt)).toHaveCount(1)
    await expect
      .poll(async () => {
        const saved = await savedMessages(request, conversationId)
        return saved.filter((m) => m.content === prompt || m.content === answer).map((m) => m.role)
      })
      .toEqual(['user', 'assistant'])
  } finally {
    await apiDeleteOk(request, `${API_BASE}/api/agents/${parentAgentId}`, csrfHeaders)
    await apiDeleteOk(request, `${API_BASE}/api/agents/${setup.childAgentId}`, csrfHeaders)
  }
})
