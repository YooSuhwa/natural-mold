import { API_BASE, apiDeleteOk, apiGetJson, expect, isRecord, test } from './fixtures'
import { sendMessageForRun, setupLangGraphV3Agent } from './langgraph-v3-helpers'

test('archives an agent deleted during a durable run and cancels the run', async ({
  page,
  request,
}) => {
  test.setTimeout(120_000)
  const setup = await setupLangGraphV3Agent(request)
  try {
    await page.goto(`/agents/${setup.parentAgentId}/conversations/${setup.conversationId}`)
    const runId = await sendMessageForRun(page, setup.conversationId, 'E2E_VISUAL_SLOW_STREAM')
    const archived = await request.delete(`${API_BASE}/api/agents/${setup.parentAgentId}`, {
      headers: setup.csrfHeaders,
    })
    expect(archived.status()).toBe(204)
    await expect
      .poll(
        async () => {
          const run = await apiGetJson(
            request,
            `${API_BASE}/api/conversations/${setup.conversationId}/runs/${runId}`,
          )
          return isRecord(run) && typeof run.status === 'string' ? run.status : null
        },
        { timeout: 45_000, intervals: [500, 1000, 2000] },
      )
      .toBe('canceled')
  } finally {
    await apiDeleteOk(request, `${API_BASE}/api/agents/${setup.parentAgentId}`, setup.csrfHeaders)
    await apiDeleteOk(request, `${API_BASE}/api/agents/${setup.childAgentId}`, setup.csrfHeaders)
  }
})
