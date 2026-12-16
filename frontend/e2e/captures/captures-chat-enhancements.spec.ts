import { examples } from './shareable.cjs'
import type { APIRequestContext, Page } from '@playwright/test'
import { API_BASE, apiPostJson, isRecord, test, type CsrfHeaders } from '../fixtures'
import {
  sendMessage,
  setupLangGraphV3Agent,
  waitForActiveRun,
  waitForRunStatus,
} from '../langgraph-v3-helpers'
import { capture, DESKTOP_VIEWPORT } from './_capture-helpers'


const WAVE = 'wave6-chat-enhancements'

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

async function gotoChat(page: Page, agentId: string, conversationId: string): Promise<void> {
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

async function settleStream(page: Page, timeout = 90_000): Promise<void> {
  const stop = page.locator('[data-moldy-stop-button="true"]:visible').last()
  await stop.waitFor({ state: 'visible', timeout: 10_000 }).catch(() => {})
  await stop.waitFor({ state: 'hidden', timeout }).catch(() => {})
  await page.waitForTimeout(800)
}

test.describe('Wave 6 — chat enhancement captures', () => {
  test.skip(process.env.E2E_CAPTURE_TOUR !== '1', 'Set E2E_CAPTURE_TOUR=1 to run the capture tour')

  test('captures ask_user variants, expanded search, todos, chart, agent popover', async ({
    page,
    request,
  }) => {
    test.setTimeout(600_000)
    await page.setViewportSize(DESKTOP_VIEWPORT)
    const setup = await setupLangGraphV3Agent(request)
    const { parentAgentId: agentId, childAgentId, csrfHeaders } = setup

    type Step = { readonly file: string; readonly title: string; readonly run: (cid: string) => Promise<void> }

    const send = async (cid: string, prompt: string): Promise<void> => {
      await gotoChat(page, agentId, cid)
      await sendMessage(page, prompt)
    }

    const steps: Step[] = [
      {
        file: '01-ask-user-single.png',
        title: '간식 선택',
        run: async (cid) => {
          await send(cid, examples.ko.tour.ASK_USER_FRUIT)
          await page.getByText(/어떤 과일이 좋아요|🍎 꿀사과/).last().waitFor({ state: 'visible', timeout: 30_000 }).catch(() => {})
          await page.waitForTimeout(500)
        },
      },
      {
        file: '02-ask-user-multi.png',
        title: '관심 운동 선택',
        run: async (cid) => {
          await send(cid, examples.ko.tour.ASK_USER_MULTI)
          await page.getByText(/복수 선택|러닝|클라이밍/).last().waitFor({ state: 'visible', timeout: 30_000 }).catch(() => {})
          await page.waitForTimeout(500)
        },
      },
      {
        file: '03-ask-user-text.png',
        title: '안내문 말투',
        run: async (cid) => {
          await send(cid, examples.ko.tour.ASK_USER_TEXT)
          await page.getByText(/톤을 자유롭게|어떤 톤으로/).last().waitFor({ state: 'visible', timeout: 30_000 }).catch(() => {})
          await page.waitForTimeout(500)
        },
      },
      {
        file: '04-ask-user-question-flow.png',
        title: '여행 계획',
        run: async (cid) => {
          await send(cid, examples.ko.tour.ASK_USER_FLOW)
          await page.getByText(/여행 선호 조사|어디로 떠나/).last().waitFor({ state: 'visible', timeout: 30_000 }).catch(() => {})
          await page.waitForTimeout(500)
        },
      },
      {
        file: '05-search-expanded.png',
        title: '개발 자료 검색',
        run: async (cid) => {
          await send(cid, examples.ko.tour.SEARCH_GROUP)
          await settleStream(page)
          const groupHeader = page.getByText(/웹 검색|검색|tavily/).first()
          await groupHeader.click().catch(() => {})
          await page.waitForTimeout(800)
        },
      },
      {
        file: '06-genui-chart-colored.png',
        title: '주간 실적 추이',
        run: async (cid) => {
          await send(cid, examples.ko.tour.UI_DATA_CHART)
          await page.getByTestId('data-ui-chart').last().waitFor({ state: 'visible', timeout: 30_000 })
          await settleStream(page)
        },
      },
      {
        file: '07-todos-plan.png',
        title: '조사 계획',
        run: async (cid) => {
          await send(cid, examples.ko.tour.LANGGRAPH_V3_SLOW)
          const runId = await waitForActiveRun(request, cid).catch(() => '')
          await page.getByText(/진행 상황 검토/).first().waitFor({ state: 'visible', timeout: 30_000 })
          if (runId) await waitForRunStatus(request, cid, runId, 'interrupted').catch(() => {})
          await page.waitForTimeout(1_500)
        },
      },
      {
        file: '08-agent-summary-popover.png',
        title: '업무 소개',
        run: async (cid) => {
          await gotoChat(page, agentId, cid)
          await page.waitForTimeout(1_500)
          await page.getByRole('button', { name: '에이전트 정보', exact: true }).click({ timeout: 15_000 })
          await page.waitForTimeout(800)
        },
      },
    ]

    try {
      for (const step of steps) {
        try {
          const cid = await freshConversation(request, csrfHeaders, agentId, step.title)
          await step.run(cid)
          await capture(page, WAVE, step.file)
        } catch (error) {
          throw new Error(`Chat capture failed for ${step.file}`, { cause: error })
        }
      }
    } finally {
      await request.delete(`${API_BASE}/api/agents/${agentId}`, { headers: csrfHeaders }).catch(() => {})
      await request.delete(`${API_BASE}/api/agents/${childAgentId}`, { headers: csrfHeaders }).catch(() => {})
    }
  })
})
