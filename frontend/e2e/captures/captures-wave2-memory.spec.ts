import { examples } from './shareable.cjs'
import type { APIRequestContext, Page } from '@playwright/test'
import {
  API_BASE,
  apiGetJson,
  apiPostJson,
  expect,
  isRecord,
  test,
  type CsrfHeaders,
} from '../fixtures'
import { sendMessage, setupLangGraphV3Agent } from '../langgraph-v3-helpers'
import { capture, DESKTOP_VIEWPORT, settle, warmUpChatRoute } from './_capture-helpers'


const WAVE = 'wave2-memory'
const MEMORY_FINAL = '기억할 내용을 정리했어요.'
const SAVE_CONTENT = '사용자는 결론 먼저, 표 중심의 보고서를 선호한다.'
const PROPOSE_CONTENT = '매주 월요일 아침에 주간 계획 브리핑을 받고 싶어한다.'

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

async function setWritePolicy(
  request: APIRequestContext,
  csrfHeaders: CsrfHeaders,
  policy: 'auto' | 'ask',
): Promise<void> {
  const response = await request.patch(`${API_BASE}/api/me/memory-settings`, {
    headers: csrfHeaders,
    data: { memory_write_policy: policy },
  })
  expect(response.ok()).toBe(true)
}

async function clearMemories(
  request: APIRequestContext,
  csrfHeaders: CsrfHeaders,
): Promise<void> {
  const existing = await apiGetJson(request, `${API_BASE}/api/memories?scope=all`)
  if (!Array.isArray(existing)) return
  for (const row of existing) {
    if (!isRecord(row) || typeof row.id !== 'string') continue
    const response = await request.delete(`${API_BASE}/api/memories/${row.id}`, {
      headers: csrfHeaders,
    })
    expect(response.ok()).toBe(true)
  }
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

test.describe('Wave 2 memory lifecycle captures', () => {
  test.skip(process.env.E2E_CAPTURE_TOUR !== '1', 'Set E2E_CAPTURE_TOUR=1 to run the capture tour')

  test.beforeAll(async ({ browser }) => {
    test.setTimeout(300_000)
    await warmUpChatRoute(browser)
  })

  test('walks the memory save/propose/approve/reject/edit/recall lifecycle', async ({
    page,
    request,
  }) => {
    test.setTimeout(600_000)
    await page.setViewportSize(DESKTOP_VIEWPORT)
    const setup = await setupLangGraphV3Agent(request)
    const { csrfHeaders } = setup
    await clearMemories(request, csrfHeaders)

    try {
      await setWritePolicy(request, csrfHeaders, 'auto')
      const autoConversationId = await createConversation(
        request,
        csrfHeaders,
        setup.parentAgentId,
        '메모리 자동 저장',
      )
      await gotoChat(page, setup.parentAgentId, autoConversationId)
      await sendMessage(page, examples.ko.tour.MEMORY_SAVE)
      await expect(page.getByText(MEMORY_FINAL).first()).toBeVisible({ timeout: 120_000 })

      const memoryCard = page.getByTestId('memory-tool-card').last()
      await expect(memoryCard.getByText('저장됨')).toBeVisible({ timeout: 30_000 })
      await memoryCard.getByText('저장됨').click()
      await expect(memoryCard.getByText(SAVE_CONTENT).first()).toBeVisible({ timeout: 10_000 })
      await settle(page)
      await capture(page, WAVE, '00-memory-auto-saved-pill.png')

      await setWritePolicy(request, csrfHeaders, 'ask')
      const proposeConversationId = await createConversation(
        request,
        csrfHeaders,
        setup.parentAgentId,
        '메모리 저장 제안',
      )
      await gotoChat(page, setup.parentAgentId, proposeConversationId)
      await sendMessage(page, examples.ko.tour.MEMORY_PROPOSE)
      await expect(page.getByText(MEMORY_FINAL).first()).toBeVisible({ timeout: 120_000 })

      const proposalCard = page.getByTestId('memory-tool-card').last()
      await expect(proposalCard.getByText('저장 제안')).toBeVisible({ timeout: 30_000 })
      await expect(proposalCard.getByText(PROPOSE_CONTENT).first()).toBeVisible({ timeout: 10_000 })
      await expect(proposalCard.getByTestId('memory-proposal-approve')).toBeVisible()
      await expect(proposalCard.getByTestId('memory-proposal-reject')).toBeVisible()
      await expect(proposalCard.getByTestId('memory-proposal-edit')).toBeVisible()
      await settle(page)
      await capture(page, WAVE, '01-memory-proposal-card.png')

      await proposalCard.getByTestId('memory-proposal-approve').click()
      await expect(proposalCard.getByText('저장됨')).toBeVisible({ timeout: 30_000 })
      await settle(page)
      await capture(page, WAVE, '02-memory-proposal-approved.png')

      const rejectConversationId = await createConversation(
        request,
        csrfHeaders,
        setup.parentAgentId,
        '메모리 저장 거절',
      )
      await gotoChat(page, setup.parentAgentId, rejectConversationId)
      await sendMessage(page, examples.ko.tour.MEMORY_PROPOSE)
      await expect(page.getByText(MEMORY_FINAL).first()).toBeVisible({ timeout: 120_000 })
      const rejectCard = page.getByTestId('memory-tool-card').last()
      await expect(rejectCard.getByTestId('memory-proposal-reject')).toBeVisible({
        timeout: 30_000,
      })
      await rejectCard.getByTestId('memory-proposal-reject').click()
      await expect(rejectCard.getByText('저장 안 함')).toBeVisible({ timeout: 30_000 })
      await settle(page)
      await capture(page, WAVE, '03-memory-proposal-rejected.png')

      const editConversationId = await createConversation(
        request,
        csrfHeaders,
        setup.parentAgentId,
        '메모리 수정 후 저장',
      )
      await gotoChat(page, setup.parentAgentId, editConversationId)
      await sendMessage(page, examples.ko.tour.MEMORY_PROPOSE)
      await expect(page.getByText(MEMORY_FINAL).first()).toBeVisible({ timeout: 120_000 })
      const editCard = page.getByTestId('memory-tool-card').last()
      await expect(editCard.getByTestId('memory-proposal-edit')).toBeVisible({ timeout: 30_000 })
      await editCard.getByTestId('memory-proposal-edit').click()
      const editor = editCard.getByRole('textbox')
      await expect(editor).toBeVisible({ timeout: 10_000 })
      await editor.fill('매주 월요일 오전 9시에 주간 계획 브리핑을 받고 싶어한다.')
      await settle(page)
      await capture(page, WAVE, '04-memory-proposal-editing.png')
      await editCard.getByTestId('memory-proposal-edit-approve').click()
      await expect(editCard.getByText('저장됨')).toBeVisible({ timeout: 30_000 })
      await expect(
        editCard.getByText('매주 월요일 오전 9시에 주간 계획 브리핑을 받고 싶어한다.').first(),
      ).toBeVisible()
      await settle(page)
      await capture(page, WAVE, '05-memory-proposal-edit-approved.png')

      const recallConversationId = await createConversation(
        request,
        csrfHeaders,
        setup.parentAgentId,
        '기억 회상 확인',
      )
      await gotoChat(page, setup.parentAgentId, recallConversationId)
      await sendMessage(page, '지난번에 말한 취향대로 정리해줘')
      const recallChip = page.locator('[data-moldy-memory-recall]')
      await expect(recallChip).toBeVisible({ timeout: 60_000 })
      await expect(recallChip.getByText('3개')).toBeVisible({ timeout: 15_000 })
      await recallChip.getByText('기억 참고').click()
      await expect(recallChip.getByText(SAVE_CONTENT).first()).toBeVisible({ timeout: 10_000 })
      await settle(page)
      await capture(page, WAVE, '06-memory-recall-full-circle.png')

      await gotoChat(page, setup.parentAgentId, recallConversationId)
      await expect(recallChip).toBeVisible({ timeout: 60_000 })
      await recallChip.getByText('기억 참고').click()
      await expect(recallChip.getByText(SAVE_CONTENT).first()).toBeVisible({ timeout: 15_000 })
      await expect(recallChip.getByText('<redacted>')).toHaveCount(0)
    } finally {
      await setWritePolicy(request, csrfHeaders, 'ask')
      await clearMemories(request, csrfHeaders)
    }
  })
})
