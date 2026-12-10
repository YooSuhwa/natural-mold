import type { APIRequestContext, Page } from '@playwright/test'
import { API_BASE, apiPostJson, expect, isRecord, test, type CsrfHeaders } from '../fixtures'
import { sendMessage, setupLangGraphV3Agent } from '../langgraph-v3-helpers'
import { capture, DESKTOP_VIEWPORT, settle, warmUpChatRoute } from './_capture-helpers'


const WAVE = 'wave2-followup'
const SUGGESTION = '방금 답변을 표로 정리해줘'
const SCRIPTED_READY = 'E2E scripted document model is ready.'
const FIRST_MESSAGE = '오늘 할 일 정리해줘'
const SECOND_MESSAGE = '어제 회의록 요약해줘'

async function createConversation(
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
  if (!isRecord(convo) || typeof convo.id !== 'string') throw new Error('conversation create failed')
  return convo.id
}

async function gotoChat(page: Page, agentId: string, conversationId: string): Promise<void> {
  await page.goto(`/agents/${agentId}/conversations/${conversationId}`, {
    waitUntil: 'domcontentloaded',
    timeout: 280_000,
  })
  await page
    .locator('textarea[data-moldy-composer-input="true"]')
    .last()
    .waitFor({ state: 'visible', timeout: 120_000 })
}

test.describe('Wave 2 follow-up ghost + composer history captures', () => {
  test.skip(process.env.E2E_CAPTURE_TOUR !== '1', 'Set E2E_CAPTURE_TOUR=1 to run the capture tour')

  test.beforeAll(async ({ browser }) => {
    test.setTimeout(300_000)
    await warmUpChatRoute(browser)
  })

  test('walks the ghost suggestion + input history story', async ({ page, request }) => {
    test.setTimeout(600_000)
    await page.setViewportSize(DESKTOP_VIEWPORT)
    const setup = await setupLangGraphV3Agent(request)
    const { csrfHeaders } = setup

    const conversationId = await createConversation(
      request,
      csrfHeaders,
      setup.parentAgentId,
      'Follow-up 데모',
    )
    await gotoChat(page, setup.parentAgentId, conversationId)
    const composer = page.locator('textarea[data-moldy-composer-input="true"]').last()
    const ghost = page.locator('[data-moldy-followup-ghost]')

    await sendMessage(page, FIRST_MESSAGE)
    await expect(page.getByText(SCRIPTED_READY).first()).toBeVisible({ timeout: 120_000 })
    await expect(ghost).toBeVisible({ timeout: 30_000 })
    await expect(ghost.getByText(SUGGESTION)).toBeVisible()
    await settle(page)
    await capture(page, WAVE, '00-ghost-suggestion.png')

    await composer.click()
    await page.keyboard.press('ArrowRight')
    await expect(composer).toHaveValue(SUGGESTION, { timeout: 10_000 })
    await expect(ghost).toBeHidden()
    await settle(page)
    await capture(page, WAVE, '01-ghost-accepted-arrow-right.png')

    await composer.fill('')
    await sendMessage(page, SECOND_MESSAGE)
    await expect(page.getByText(SCRIPTED_READY).nth(1)).toBeVisible({ timeout: 120_000 })
    await expect(ghost).toBeVisible({ timeout: 30_000 })
    await composer.pressSequentially('직')
    await expect(ghost).toBeHidden()
    await settle(page)
    await capture(page, WAVE, '02-ghost-dismissed-by-typing.png')
    await composer.fill('')
    await expect(ghost).toBeVisible({ timeout: 10_000 })
    await composer.press('Escape')
    await expect(ghost).toBeHidden()

    await composer.pressSequentially('작성 중이던 초안')
    await composer.press('ArrowUp')
    await expect(composer).toHaveValue(SECOND_MESSAGE, { timeout: 10_000 })
    await composer.press('ArrowUp')
    await expect(composer).toHaveValue(FIRST_MESSAGE, { timeout: 10_000 })
    await settle(page)
    await capture(page, WAVE, '03-history-arrow-up.png')
    await composer.press('ArrowDown')
    await expect(composer).toHaveValue(SECOND_MESSAGE, { timeout: 10_000 })
    await composer.press('ArrowDown')
    await expect(composer).toHaveValue('작성 중이던 초안', { timeout: 10_000 })
    await settle(page)
    await capture(page, WAVE, '04-history-draft-restored.png')

    await composer.fill('')
    const toggle = page.locator('[data-moldy-followup-toggle]').last()
    await expect(toggle).toHaveAttribute('data-moldy-followup-toggle', 'on')
    await toggle.click()
    await expect(toggle).toHaveAttribute('data-moldy-followup-toggle', 'off')
    await sendMessage(page, '토글 끈 상태 확인')
    await expect(page.getByText(SCRIPTED_READY).nth(2)).toBeVisible({ timeout: 120_000 })
    await expect(ghost).toBeHidden()
    await settle(page)
    await capture(page, WAVE, '05-followup-toggle-off.png')

    await toggle.click()
    await expect(toggle).toHaveAttribute('data-moldy-followup-toggle', 'on')
  })
})
