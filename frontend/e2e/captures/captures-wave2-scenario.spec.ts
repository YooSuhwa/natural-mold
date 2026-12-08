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
import {
  approveExecuteInSkill,
  sendMessage,
  setupLangGraphV3Agent,
} from '../langgraph-v3-helpers'
import { capture, DESKTOP_VIEWPORT, settle, warmUpChatRoute } from './_capture-helpers'


const WAVE = 'wave2-scenario'
const FINAL_TEXT = 'E2E LangGraph v3 validation complete'
const RICH_FINAL = 'E2E rich search rendering complete.'
const SHOP_FINAL = 'E2E shop search rendering complete.'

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

async function resetMemories(
  request: APIRequestContext,
  csrfHeaders: CsrfHeaders,
  records: readonly Record<string, unknown>[],
): Promise<void> {
  const existing = await apiGetJson(request, `${API_BASE}/api/memories?scope=all`)
  if (Array.isArray(existing)) {
    for (const row of existing) {
      if (!isRecord(row) || typeof row.id !== 'string') continue
      const response = await request.delete(`${API_BASE}/api/memories/${row.id}`, {
        headers: csrfHeaders,
      })
      expect(response.ok()).toBe(true)
    }
  }
  for (const data of records) {
    const record = await apiPostJson(request, `${API_BASE}/api/memories`, csrfHeaders, data)
    if (!isRecord(record) || typeof record.id !== 'string') throw new Error('memory create failed')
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

test.describe('Wave 2 scenario captures', () => {
  test.skip(process.env.E2E_CAPTURE_TOUR !== '1', 'Set E2E_CAPTURE_TOUR=1 to run the capture tour')

  test.beforeAll(async ({ browser }) => {
    test.setTimeout(300_000)
    await warmUpChatRoute(browser)
  })

  test('walks the Wave 2 story and captures every surface', async ({ page, request }) => {
    test.setTimeout(600_000)
    await page.setViewportSize(DESKTOP_VIEWPORT)
    const setup = await setupLangGraphV3Agent(request)
    const { csrfHeaders } = setup

    await resetMemories(request, csrfHeaders, [
      {
        scope: 'user',
        content: '답변은 한국어로, 결론부터 정리하는 것을 선호한다.',
      },
      {
        scope: 'agent',
        agent_id: setup.parentAgentId,
        content: '리포트는 표와 3줄 요약 중심으로 작성한다.',
      },
    ])

    const searchConversationId = await createConversation(
      request,
      csrfHeaders,
      setup.parentAgentId,
      'Wave2 검색 리서치',
    )
    await gotoChat(page, setup.parentAgentId, searchConversationId)
    await sendMessage(page, '에이전트 실행 환경 조사해줘 E2E_SEARCH_RICH')
    await expect(page.getByText(RICH_FINAL).first()).toBeVisible({ timeout: 120_000 })

    const memoryChip = page.locator('[data-moldy-memory-recall]')
    await expect(memoryChip).toBeVisible({ timeout: 30_000 })
    await expect(memoryChip.getByText('2개')).toBeVisible({ timeout: 10_000 })

    const answerBox = page.locator('[data-moldy-search-answer]')
    await expect(answerBox).toBeVisible({ timeout: 30_000 })
    await expect(answerBox.getByText(/에이전트 실행 환경는/)).toBeVisible()
    await expect(page.getByText('에이전트 실행 환경 아키텍처 개요')).toBeVisible()
    await settle(page)
    await capture(page, WAVE, '00-search-rich-answer-and-memory-chip.png')

    await memoryChip.getByText('기억 참고').click()
    await expect(memoryChip.getByText('답변은 한국어로, 결론부터 정리하는 것을 선호한다.')).toBeVisible(
      { timeout: 10_000 },
    )
    await settle(page)
    await capture(page, WAVE, '01-memory-recall-expanded.png')
    await memoryChip.getByText('기억 참고').click()

    await sendMessage(page, '무선 키보드 최저가 알려줘 E2E_SEARCH_SHOP')
    await expect(page.getByText(SHOP_FINAL).first()).toBeVisible({ timeout: 120_000 })
    const priceRow = page.locator('[data-moldy-search-price]').first()
    await expect(priceRow).toBeVisible({ timeout: 30_000 })
    await expect(page.locator('[data-moldy-search-thumbnail]').first()).toBeVisible()
    await expect(page.getByText('최저 42,900원')).toBeVisible()
    await settle(page)
    await capture(page, WAVE, '02-search-shop-thumbnail-price.png')

    const missionConversationId = await createConversation(
      request,
      csrfHeaders,
      setup.parentAgentId,
      'Wave2 팀 미션',
    )
    await gotoChat(page, setup.parentAgentId, missionConversationId)
    await sendMessage(
      page,
      `위키 리포트 준비해줘 E2E_LANGGRAPH_V3 subagent=${setup.childRuntimeName}`,
    )

    const teamStrip = page.locator('[data-moldy-team-strip]')
    await expect(teamStrip).toBeVisible({ timeout: 90_000 })
    await expect(teamStrip.getByText(setup.childName)).toBeVisible({ timeout: 30_000 })
    await settle(page)
    await capture(page, WAVE, '03-team-strip-live.png')

    await approveExecuteInSkill(page)
    await expect(page.getByText(FINAL_TEXT).first()).toBeVisible({ timeout: 180_000 })

    await expect(teamStrip.getByText('1/1 완료')).toBeVisible({ timeout: 30_000 })

    const terminalCard = page.getByTestId('data-ui-terminal').last()
    await expect(terminalCard).toBeVisible({ timeout: 60_000 })
    await terminalCard.scrollIntoViewIfNeeded()
    await settle(page)
    await capture(page, WAVE, '04-team-strip-done-terminal-card.png')

    await teamStrip.getByText(setup.childName).click()
    const rail = page.getByRole('complementary')
    await expect(rail.getByText(setup.childName).first()).toBeVisible({ timeout: 30_000 })
    await settle(page)
    await capture(page, WAVE, '05-team-chip-opens-rail.png')

    await gotoChat(page, setup.parentAgentId, missionConversationId)
    await expect(teamStrip).toBeVisible({ timeout: 90_000 })
    const skillPill = page.locator('[data-moldy-skill-execution="docx-document"]').last()
    await expect(skillPill).toBeVisible({ timeout: 60_000 })
    const fileChip = skillPill.locator('[data-moldy-skill-file]').first()
    await expect(fileChip).toBeVisible({ timeout: 30_000 })
    await skillPill.scrollIntoViewIfNeeded()
    await settle(page)
    await capture(page, WAVE, '06-skill-pill-files-after-reload.png')

    await resetMemories(request, csrfHeaders, [])
  })
})
