import { API_BASE, apiDeleteOk, expect, test } from './fixtures'
import { savedMessages } from './helpers/ag-ui-cutover'
import { sendMessage, setupLangGraphV3Agent } from './langgraph-v3-helpers'

test.skip(process.env.PW_SKIP_BACKEND === '1', 'Requires the FastAPI backend')
test.skip(process.env.NEXT_PUBLIC_CHAT_RUNTIME !== 'ag_ui', 'Requires the AG-UI client')

test('reattaches one active AG-UI stream after reload and restores each message once', async ({
  page,
  request,
}) => {
  const setup = await setupLangGraphV3Agent(request)
  const { conversationId, parentAgentId, csrfHeaders } = setup
  const prompt = 'E2E_SLOW_STREAM reconnect without duplicate messages'
  const answer = 'E2E slow stream completed after detached navigation.'
  const prefix = `/api/conversations/${conversationId}/ag-ui`
  try {
    await page.goto(`/agents/${parentAgentId}/conversations/${conversationId}`)
    await sendMessage(page, prompt)
    await expect(page.getByText('E2E slow', { exact: false })).toBeVisible()
    const [attached] = await Promise.all([
      page.waitForResponse((response) => {
        const url = new URL(response.url())
        return (
          response.ok() &&
          response.request().method() === 'GET' &&
          url.pathname === prefix + '/stream' &&
          url.searchParams.has('runId')
        )
      }),
      page.reload(),
    ])
    expect(await attached.headerValue('content-type')).toContain('text/event-stream')
    await expect(page.getByText(answer, { exact: true })).toHaveCount(1)
    await expect(page.getByText(prompt, { exact: true })).toHaveCount(1)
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
