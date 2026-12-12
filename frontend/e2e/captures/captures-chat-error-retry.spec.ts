import { examples } from './shareable.cjs'
import type { APIRequestContext, Page } from '@playwright/test'
import { API_BASE, apiPostJson, expect, isRecord, test, type CsrfHeaders } from '../fixtures'
import {
  sendMessageForRun,
  setupLangGraphV3Agent,
  waitForAcceptedRunStart,
  waitForRunStatus,
} from '../langgraph-v3-helpers'
import {
  capture,
  captureLocator,
  DESKTOP_VIEWPORT,
  settle,
  warmUpChatRoute,
} from './_capture-helpers'


const WAVE = 'wave-chat-error-retry'

async function freshConversation(
  request: APIRequestContext,
  csrfHeaders: CsrfHeaders,
  agentId: string,
  title: string,
): Promise<string> {
  const convo = await apiPostJson(
    request,
    `${API_BASE}/api/agents/${agentId}/conversations`,
    csrfHeaders,
    { title },
  )
  if (!isRecord(convo) || typeof convo.id !== 'string')
    throw new Error('conversation create failed')
  return convo.id
}

async function gotoChat(page: Page, agentId: string, conversationId: string): Promise<void> {
  await page.goto(`/agents/${agentId}/conversations/${conversationId}`, {
    waitUntil: 'domcontentloaded',
    timeout: 180_000,
  })
  await page
    .locator('textarea[data-moldy-composer-input="true"]')
    .last()
    .waitFor({ state: 'visible', timeout: 90_000 })
}

test.describe('Chat error + retry captures', () => {
  test.skip(process.env.E2E_CAPTURE_TOUR !== '1', 'Set E2E_CAPTURE_TOUR=1 to run the capture tour')

  test.beforeAll(async ({ browser }) => {
    test.setTimeout(300_000)
    await warmUpChatRoute(browser)
  })

  test('captures the error bubble and retry action', async ({ page, request }) => {
    test.setTimeout(300_000)
    await page.setViewportSize(DESKTOP_VIEWPORT)
    const setup = await setupLangGraphV3Agent(request)
    const { parentAgentId: agentId, csrfHeaders } = setup

    const conversationId = await freshConversation(
      request,
      csrfHeaders,
      agentId,
      '도착한 자료 확인',
    )
    await gotoChat(page, agentId, conversationId)

    const runId = await sendMessageForRun(page, conversationId, examples.ko.tour.ERROR)
    await waitForRunStatus(request, conversationId, runId, 'failed')

    const retryButton = page.getByRole('button', { name: '다시 시도' })
    await expect(retryButton).toBeVisible({ timeout: 30_000 })
    await settle(page)
    await capture(page, WAVE, '01-error-bubble.png')

    const errorBubble = page.locator('[data-moldy-message-role="assistant"]').last()
    await captureLocator(errorBubble, WAVE, '02-error-bubble-element.png')

    const retryRunId = await waitForAcceptedRunStart(page, conversationId, () =>
      retryButton.click(),
    )
    expect(retryRunId).not.toBe(runId)
    await waitForRunStatus(request, conversationId, retryRunId, 'failed')
    await capture(page, WAVE, '03-retry-clicked.png')
  })
})
