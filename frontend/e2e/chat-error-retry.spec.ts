import { API_BASE, apiPostJson, expect, isRecord, test } from './fixtures'
import {
  sendMessageForRun,
  setupLangGraphV3Agent,
  waitForAcceptedRunStart,
  waitForRunStatus,
} from './langgraph-v3-helpers'

test.describe('Chat error retry (v3, G2)', () => {
  test('failed run shows an error bubble and retry re-runs the exact failed durable input', async ({
    page,
    request,
  }) => {
    test.setTimeout(180_000)
    const setup = await setupLangGraphV3Agent(request)
    const { parentAgentId: agentId, csrfHeaders } = setup

    const convo = await apiPostJson(
      request,
      `${API_BASE}/api/agents/${agentId}/conversations`,
      csrfHeaders,
      { title: 'error-retry' },
    )
    if (!isRecord(convo) || typeof convo.id !== 'string')
      throw new Error('conversation create failed')
    const conversationId = convo.id

    await page.goto(`/agents/${agentId}/conversations/${conversationId}`, {
      waitUntil: 'domcontentloaded',
      timeout: 180_000,
    })
    await page
      .locator('textarea[data-moldy-composer-input="true"]')
      .last()
      .waitFor({ state: 'visible', timeout: 90_000 })

    const runId = await sendMessageForRun(page, conversationId, 'E2E_ERROR 강제 실패')
    await waitForRunStatus(request, conversationId, runId, 'failed')

    const retryButton = page.getByRole('button', { name: '다시 시도' })
    await expect(retryButton).toBeVisible({ timeout: 30_000 })

    const retryRunId = await waitForAcceptedRunStart(page, conversationId, () =>
      retryButton.click(),
    )
    expect(retryRunId).not.toBe(runId)
    await waitForRunStatus(request, conversationId, retryRunId, 'failed')

    await expect(page.getByRole('button', { name: '다시 시도' })).toBeVisible({ timeout: 30_000 })
  })
})
