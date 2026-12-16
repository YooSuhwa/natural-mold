import { examples } from './shareable.cjs'
import type { APIRequestContext, Page } from '@playwright/test'
import { API_BASE, apiPostJson, expect, isRecord, test, type CsrfHeaders } from '../fixtures'
import {
  approveExecuteInSkill,
  sendMessage,
  setupLangGraphV3Agent,
  waitForActiveRun,
  waitForRunStatus,
} from '../langgraph-v3-helpers'
import {
  capture,
  captureLocator,
  DESKTOP_VIEWPORT,
  settle,
  warmUpChatRoute,
} from './_capture-helpers'


const WAVE = 'wave4-chat-states'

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
  if (!isRecord(convo) || typeof convo.id !== 'string') throw new Error('conversation create failed')
  return convo.id
}

async function settleStream(page: Page, timeout = 90_000): Promise<void> {
  const stop = page.locator('[data-moldy-stop-button="true"]:visible').last()
  await stop.waitFor({ state: 'visible', timeout: 10_000 }).catch(() => {})
  await stop.waitFor({ state: 'hidden', timeout }).catch(() => {})
  await page.waitForTimeout(800)
}

test.describe('Wave 4 — chat state captures', () => {
  test.skip(process.env.E2E_CAPTURE_TOUR !== '1', 'Set E2E_CAPTURE_TOUR=1 to run the capture tour')

  test.beforeAll(async ({ browser }) => {
    test.setTimeout(300_000)
    await warmUpChatRoute(browser)
  })

  test('captures the chat UI component matrix', async ({ page, request }) => {
    test.setTimeout(600_000)
    await page.setViewportSize(DESKTOP_VIEWPORT)
    const setup = await setupLangGraphV3Agent(request)
    const { parentAgentId: agentId, childAgentId, csrfHeaders } = setup

    type Step = {
      readonly file: string
      readonly title: string
      readonly run: (conversationId: string) => Promise<void>
      readonly captureMessageEl?: boolean
    }

    const gotoChat = async (conversationId: string): Promise<void> => {
      for (let attempt = 1; attempt <= 2; attempt += 1) {
        try {
          await page.goto(`/agents/${agentId}/conversations/${conversationId}`, {
            waitUntil: 'domcontentloaded',
            timeout: 180_000,
          })
          return
        } catch (error) {
          if (attempt === 2) throw error
          await page.waitForTimeout(2_000)
        }
      }
    }

    const goAndSend = async (conversationId: string, prompt: string): Promise<void> => {
      await gotoChat(conversationId)
      await sendMessage(page, prompt)
    }

    const steps: Step[] = [
      {
        file: '01-empty-state.png',
        title: '새 대화',
        run: async (conversationId) => {
          await gotoChat(conversationId)
          await page
            .locator('textarea[data-moldy-composer-input="true"]')
            .last()
            .waitFor({ state: 'visible', timeout: 90_000 })
          await settle(page)
        },
      },
      {
        file: '02-rich-markdown.png',
        title: '운동 계획',
        captureMessageEl: true,
        run: async (conversationId) => {
          await goAndSend(
            conversationId,
            '체크리스트, 표, TypeScript 코드, 수식, 이미지, 링크, 인용문, Mermaid 다이어그램을 모두 포함해서 채팅 출력 예시를 보여줘',
          )
          await settleStream(page)
          await page.locator('svg').first().waitFor({ state: 'visible', timeout: 15_000 }).catch(() => {})
          await page.waitForTimeout(1_500)
        },
      },
      {
        file: '03-tool-group.png',
        title: '일정 확인',
        run: async (conversationId) => {
          await goAndSend(conversationId, examples.ko.tour.TOOL_GROUP)
          await settleStream(page)
        },
      },
      {
        file: '04-search-group.png',
        title: '개발 자료 조사',
        run: async (conversationId) => {
          await goAndSend(conversationId, examples.ko.tour.SEARCH_GROUP)
          await settleStream(page)
        },
      },
      {
        file: '05-ask-user.png',
        title: '간식 고르기',
        run: async (conversationId) => {
          await goAndSend(conversationId, examples.ko.tour.ASK_USER_FRUIT)
          await page
            .getByText(/어떤 과일이 좋아요|🍎 꿀사과|입력이 필요합니다/)
            .last()
            .waitFor({ state: 'visible', timeout: 30_000 })
            .catch(() => {})
          await settleStream(page)
        },
      },
      {
        file: '06-genui-table.png',
        title: '월간 실적표',
        run: async (conversationId) => {
          await goAndSend(conversationId, examples.ko.tour.UI_DATA_TABLE)
          await page.getByTestId('data-ui-data-table').last().waitFor({ state: 'visible', timeout: 30_000 }).catch(() => {})
          await settleStream(page)
        },
      },
      {
        file: '07-genui-chart.png',
        title: '실적 추이',
        run: async (conversationId) => {
          await goAndSend(conversationId, examples.ko.tour.UI_DATA_CHART)
          await page.getByTestId('data-ui-chart').last().waitFor({ state: 'visible', timeout: 30_000 }).catch(() => {})
          await settleStream(page)
        },
      },
      {
        file: '08-genui-stats.png',
        title: '주요 지표',
        run: async (conversationId) => {
          await goAndSend(conversationId, examples.ko.tour.UI_DATA_STATS)
          await page.getByTestId('data-ui-stats').last().waitFor({ state: 'visible', timeout: 30_000 }).catch(() => {})
          await settleStream(page)
        },
      },
      {
        file: '09-genui-terminal.png',
        title: '작업 기록',
        run: async (conversationId) => {
          await goAndSend(conversationId, examples.ko.tour.UI_DATA_TERMINAL)
          await page.getByTestId('data-ui-terminal').last().waitFor({ state: 'visible', timeout: 30_000 }).catch(() => {})
          await settleStream(page)
        },
      },
      {
        file: '10-hitl-approval.png',
        title: '주간 보고서 검토',
        run: async (conversationId) => {
          await goAndSend(conversationId, examples.ko.reportPrompt)
          await expect(page.getByText(/승인이 필요합니다|Approval Required/).last()).toBeVisible({
            timeout: 40_000,
          })
          await page.waitForTimeout(600)
        },
      },
      {
        file: '11-hitl-multi.png',
        title: '주간 보고서 발행',
        run: async (conversationId) => {
          await goAndSend(conversationId, examples.ko.tour.HITL_MULTI)
          await expect(
            page.getByText(/승인 대기 \d+건|pending approvals/).last(),
          ).toBeVisible({ timeout: 40_000 })
          await page.waitForTimeout(600)
        },
      },
      {
        file: '12-artifact-inline.png',
        title: '제품팀 주간 보고서',
        run: async (conversationId) => {
          await goAndSend(conversationId, examples.ko.reportPrompt)
          await approveExecuteInSkill(page).catch(() => {})
          await settleStream(page, 120_000)
        },
      },
      {
        file: '13-langgraph-v3-planning.png',
        title: '보고서 작성 계획',
        run: async (conversationId) => {
          await goAndSend(
            conversationId,
            examples.ko.tour.LANGGRAPH_V3_SLOW,
          )
          const runId = await waitForActiveRun(request, conversationId)
          await page
            .getByText('Render delegated subagent progress')
            .waitFor({ state: 'visible', timeout: 30_000 })
            .catch(() => {})
          await waitForRunStatus(request, conversationId, runId, 'interrupted').catch(() => {})
          await page.waitForTimeout(800)
        },
      },
      {
        file: '14-branch-picker.png',
        title: '날씨 확인',
        run: async (conversationId) => {
          await goAndSend(conversationId, '오늘 날씨 어때?')
          await settleStream(page)
          await page.getByRole('button', { name: '재생성' }).first().click().catch(() => {})
          await expect(page.getByText('2/2').first()).toBeVisible({ timeout: 40_000 }).catch(() => {})
          await page.waitForTimeout(600)
        },
      },
    ]

    try {
      for (const step of steps) {
        try {
          const conversationId = await freshConversation(request, csrfHeaders, agentId, step.title)
          await step.run(conversationId)
          if (step.captureMessageEl) {
            const el = page.locator('[data-moldy-message-role="assistant"]').last()
            await el.scrollIntoViewIfNeeded().catch(() => {})
            await captureLocator(el, WAVE, step.file)
          } else {
            await capture(page, WAVE, step.file)
          }
        } catch (error) {
          console.warn(`[capture-tour] chat-state ${step.file} failed: ${String(error)}`)
        }
      }
    } finally {
      await request.delete(`${API_BASE}/api/agents/${agentId}`, { headers: csrfHeaders }).catch(() => {})
      await request.delete(`${API_BASE}/api/agents/${childAgentId}`, { headers: csrfHeaders }).catch(() => {})
    }
  })
})
