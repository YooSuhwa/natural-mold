import { examples } from './shareable.cjs'
import type { APIRequestContext, Page } from '@playwright/test'
import { API_BASE, apiPostJson, expect, isRecord, test, type CsrfHeaders } from '../fixtures'
import { approveExecuteInSkill, sendMessage, setupLangGraphV3Agent } from '../langgraph-v3-helpers'
import {
  capture,
  captureLocator,
  DESKTOP_VIEWPORT,
  settle,
  warmUpChatRoute,
} from './_capture-helpers'

const WAVE = 'wave10-hitl-decisions'
const SINGLE_PROMPT = examples.ko.reportPrompt
const COMPLETION_MESSAGE = examples.ko.reportReady
const DOCX_PREVIEW_HEADING = examples.ko.reportTitle

async function waitForCompletedDocxCapture(page: Page): Promise<void> {
  await expect(page.getByText(COMPLETION_MESSAGE, { exact: true }).last()).toBeVisible({
    timeout: 60_000,
  })
  const renderedPage = page.locator('.moldy-docx-wrapper:visible section.moldy-docx').last()
  await expect(renderedPage).toBeVisible({ timeout: 60_000 })
  await expect(renderedPage.getByText(DOCX_PREVIEW_HEADING, { exact: true }).first()).toBeVisible({
    timeout: 30_000,
  })
}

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

interface ChatDriver {
  readonly card: ReturnType<Page['locator']>
  readonly sendAndWaitCard: (title: string, prompt: string) => Promise<void>
}

function makeChatDriver(
  page: Page,
  request: APIRequestContext,
  agentId: string,
  csrfHeaders: CsrfHeaders,
): ChatDriver {
  const card = page.locator('[data-testid^="approval-action-"]')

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

  const sendAndWaitCard = async (title: string, prompt: string): Promise<void> => {
    const conversationId = await freshConversation(request, csrfHeaders, agentId, title)
    await gotoChat(conversationId)
    await sendMessage(page, prompt)
    await expect(page.getByText(/승인이 필요합니다|Approval Required/).last()).toBeVisible({
      timeout: 40_000,
    })
    await page.waitForTimeout(600)
  }

  return { card, sendAndWaitCard }
}

async function runSteps(
  steps: ReadonlyArray<{ readonly file: string; readonly run: () => Promise<void> }>,
): Promise<void> {
  for (const step of steps) {
    try {
      await step.run()
    } catch (error) {
      throw new Error(`Approval capture failed for ${step.file}`, { cause: error })
    }
  }
}

test.describe('Wave 10 — HITL approval decision captures', () => {
  test.skip(process.env.E2E_CAPTURE_TOUR !== '1', 'Set E2E_CAPTURE_TOUR=1 to run the capture tour')

  test.beforeAll(async ({ browser }) => {
    test.setTimeout(300_000)
    await warmUpChatRoute(browser)
  })

  test('single + edit decision states', async ({ page, request }) => {
    test.setTimeout(600_000)
    await page.setViewportSize(DESKTOP_VIEWPORT)
    const setup = await setupLangGraphV3Agent(request)
    const { parentAgentId: agentId, childAgentId, csrfHeaders } = setup
    const { card, sendAndWaitCard } = makeChatDriver(page, request, agentId, csrfHeaders)

    try {
      await runSteps([
        {
          file: '01-single-card.png',
          run: async () => {
            await sendAndWaitCard('보고서 초안 확인', SINGLE_PROMPT)
            await captureLocator(card.last(), WAVE, '01-single-card.png')
          },
        },
        {
          file: '02-single-approved.png',
          run: async () => {
            await sendAndWaitCard('주간 보고서 발행', SINGLE_PROMPT)
            await approveExecuteInSkill(page)
            await expect(page.getByText('승인됨', { exact: true }).last()).toBeVisible({
              timeout: 30_000,
            })
            await waitForCompletedDocxCapture(page)
            await page.waitForTimeout(400)
            await capture(page, WAVE, '02-single-approved.png')
          },
        },
        {
          file: '03-single-rejected.png',
          run: async () => {
            await sendAndWaitCard('초안 보류', SINGLE_PROMPT)
            await page.getByRole('button', { name: '거절', exact: true }).last().click()
            await page.getByRole('button', { name: '거절 확인' }).last().click()
            await expect(page.getByText('거절됨', { exact: true }).last()).toBeVisible({
              timeout: 30_000,
            })
            await page.waitForTimeout(400)
            await capture(page, WAVE, '03-single-rejected.png')
          },
        },
        {
          file: '04-edit-card.png',
          run: async () => {
            await sendAndWaitCard('배포 지역 변경', examples.ko.tour.HITL_EDIT)
            await captureLocator(card.last(), WAVE, '04-edit-card.png')
          },
        },
        {
          file: '05-edit-field-editor.png',
          run: async () => {
            await sendAndWaitCard('배포 설정 검토', examples.ko.tour.HITL_EDIT)
            await page.getByRole('button', { name: '수정', exact: true }).last().click()
            await expect(page.getByLabel('file_path').last()).toBeVisible({ timeout: 10_000 })
            await expect(page.getByLabel('api_key').last()).toBeDisabled()
            await page.waitForTimeout(400)
            await captureLocator(card.last(), WAVE, '05-edit-field-editor.png')
          },
        },
        {
          file: '06-edit-approved.png',
          run: async () => {
            await sendAndWaitCard('배포 지역 확정', examples.ko.tour.HITL_EDIT)
            await page.getByRole('button', { name: '수정', exact: true }).last().click()
            await expect(page.getByLabel('new_string').last()).toBeVisible({ timeout: 10_000 })
            await page.getByLabel('new_string').last().fill('region: eu-west-1')
            await page.getByRole('button', { name: '수정 후 승인' }).last().click()
            await expect(page.getByText('수정 승인됨', { exact: true }).last()).toBeVisible({
              timeout: 30_000,
            })
            await page.waitForTimeout(400)
            await capture(page, WAVE, '06-edit-approved.png')
          },
        },
      ])
    } finally {
      await settle(page, 200)
      await request
        .delete(`${API_BASE}/api/agents/${agentId}`, { headers: csrfHeaders })
        .catch(() => {})
      await request
        .delete(`${API_BASE}/api/agents/${childAgentId}`, { headers: csrfHeaders })
        .catch(() => {})
    }
  })

  test('multi-action decision states', async ({ page, request }) => {
    test.setTimeout(600_000)
    await page.setViewportSize(DESKTOP_VIEWPORT)
    const setup = await setupLangGraphV3Agent(request)
    const { parentAgentId: agentId, childAgentId, csrfHeaders } = setup
    const { card } = makeChatDriver(page, request, agentId, csrfHeaders)
    const group = page.getByTestId('approval-group')

    const gotoSendMulti = async (title: string): Promise<void> => {
      const conversationId = await freshConversation(request, csrfHeaders, agentId, title)
      for (let attempt = 1; attempt <= 2; attempt += 1) {
        try {
          await page.goto(`/agents/${agentId}/conversations/${conversationId}`, {
            waitUntil: 'domcontentloaded',
            timeout: 180_000,
          })
          break
        } catch (error) {
          if (attempt === 2) throw error
          await page.waitForTimeout(2_000)
        }
      }
      await sendMessage(page, examples.ko.tour.HITL_MULTI)
      await expect(
        page.locator('[data-testid^="approval-action-"][data-hitl-active="true"]'),
      ).toBeVisible({ timeout: 40_000 })
      await page.waitForTimeout(600)
    }

    try {
      await runSteps([
        {
          file: '07-multi-card.png',
          run: async () => {
            await gotoSendMulti('주간 보고서 두 부 준비')
            await expect(group).toBeVisible({ timeout: 20_000 })
            await expect(card).toHaveCount(2, { timeout: 20_000 })
            await expect(
              page.locator('[data-testid^="approval-action-"][data-hitl-active="true"]'),
            ).toHaveCount(1)
            await page.waitForTimeout(400)
            await captureLocator(group, WAVE, '07-multi-card.png')
          },
        },
        {
          file: '08-multi-approved.png',
          run: async () => {
            await gotoSendMulti('보고서 공유 및 보관')
            await page.getByTestId('approval-approve-all-button').click({ timeout: 15_000 })
            await page.getByTestId('approval-send-batch').click()
            await expect(page.getByText('승인됨', { exact: true })).toHaveCount(2, {
              timeout: 30_000,
            })
            await expect(page.getByText('모든 액션을 결정했습니다', { exact: true })).toBeVisible()
            await expect(page.getByText(/승인 대기 2건/)).toBeHidden()
            await waitForCompletedDocxCapture(page)
            await page.waitForTimeout(400)
            await capture(page, WAVE, '08-multi-approved.png')
          },
        },
      ])
    } finally {
      await settle(page, 200)
      await request
        .delete(`${API_BASE}/api/agents/${agentId}`, { headers: csrfHeaders })
        .catch(() => {})
      await request
        .delete(`${API_BASE}/api/agents/${childAgentId}`, { headers: csrfHeaders })
        .catch(() => {})
    }
  })
})
