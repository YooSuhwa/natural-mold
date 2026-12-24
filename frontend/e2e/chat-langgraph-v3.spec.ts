import type { Page } from '@playwright/test'
import { API_BASE, apiDeleteOk, apiGetJson, apiPostJson, expect, isRecord, test } from './fixtures'
import {
  FINAL_TEXT,
  NOTES_FILE,
  REPORT_FILE,
  approveExecuteInSkill,
  expectDelegatedPlan,
  expectFinalTextVisible,
  normalizeArtifactList,
  sendMessage,
  setupLangGraphV3Agent,
  stringField,
  waitForActiveRun,
  waitForArtifact,
  waitForRunStatus,
} from './langgraph-v3-helpers'
import { readAgUiRunInput, waitForAgUiStart } from './helpers/ag-ui-run-receipt'
import { isCanceledApiRead } from './helpers/network-failure-diagnostic'
import { waitForThreadStateText } from './langgraph-v3-state-helpers'

const FRONTEND =
  process.env.E2E_BASE_URL ?? `http://localhost:${process.env.E2E_FRONTEND_PORT ?? '3000'}`
const DESKTOP_VIEWPORT = { width: 1280, height: 720 } as const
const MOBILE_VIEWPORT = { width: 390, height: 844 } as const

async function expectNoHorizontalOverflow(page: Page): Promise<void> {
  await expect
    .poll(
      async () =>
        page.evaluate(
          () => document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1,
        ),
      { timeout: 5_000, intervals: [250, 500] },
    )
    .toBe(true)
}

async function expectRestoredSubagentResult(
  page: Page,
  restored?: { conversationId: string; originalRunId: string },
): Promise<void> {
  const details = page
    .getByRole('button', { name: /하위 에이전트 세부 정보 열기|Open sub-agent details/ })
    .first()
  await expect(details).toBeVisible({ timeout: 15_000 })
  if (restored) {
    await Promise.all([
      expectJobList(page, restored.conversationId, restored.originalRunId),
      details.click(),
    ])
  } else {
    await details.click()
  }
  const childRail = page
    .getByRole('complementary')
    .and(page.locator('[data-slot="chat-right-rail"]'))
  await expect(childRail.getByText('E2E subagent scoped result ready.').first()).toBeVisible()
  await childRail.getByRole('button', { name: '패널 닫기' }).click()
}

async function expectJobList(page: Page, conversationId: string, runId: string | null) {
  const response = await page.waitForResponse((candidate) => {
    const url = new URL(candidate.url())
    return (
      candidate.request().method() === 'GET' &&
      url.origin === new URL(API_BASE).origin &&
      url.pathname === `/api/conversations/${conversationId}/independent-jobs` &&
      url.searchParams.get('run_id') === runId
    )
  })
  expect(response.status()).toBe(200)
  expect(await response.json()).toMatchObject({ jobs: expect.any(Array) })
}

test.describe('AG-UI chat runtime', () => {
  test.skip(process.env.PW_SKIP_BACKEND === '1', 'Requires the FastAPI backend')

  test('streams DeepAgents state, subagents, artifacts, usage, replay, and share chips', async ({
    page,
    request,
    browser,
    errors,
  }) => {
    test.setTimeout(180_000)
    page.setDefaultTimeout(15_000)
    const setup = await setupLangGraphV3Agent(request)
    const runStartCommands: string[] = []
    page.on('request', (req) => {
      const input = readAgUiRunInput(req, setup.conversationId)
      if (input && !input.resume?.length) runStartCommands.push(req.url())
    })

    try {
      await Promise.all([
        expectJobList(page, setup.conversationId, null),
        page.goto(`/agents/${setup.parentAgentId}/conversations/${setup.conversationId}`),
      ])
      const started = await waitForAgUiStart(
        page,
        () => sendMessage(page, `E2E_LANGGRAPH_V3 subagent=${setup.childRuntimeName}`),
        setup.conversationId,
      )
      const originalRunId = await waitForActiveRun(request, setup.conversationId)
      await waitForRunStatus(request, setup.conversationId, originalRunId, 'interrupted')
      expect(started.runId).toBe(originalRunId)
      await errors.expectCompletedStream(started.request)
      await expectDelegatedPlan(page)
      await expect(page.getByText(/승인이 필요합니다|Approval Required/).last()).toBeVisible()

      await waitForThreadStateText(
        request,
        setup.conversationId,
        'Render delegated subagent progress',
      )
      await errors.expectReadyForReload(setup.conversationId)
      await Promise.all([
        expectJobList(page, setup.conversationId, originalRunId),
        page.reload(),
      ])
      await expect(page.getByText(/승인이 필요합니다|Approval Required/).last()).toBeVisible({
        timeout: 30_000,
      })
      const card = page.getByTestId('approval-action-0')
      await expect(card.getByText('문서 만들기', { exact: true })).toBeVisible({ timeout: 30_000 })
      await expect(card).not.toContainText(/docx-document|execute_in_skill|skill_directory/)
      expect(runStartCommands).toHaveLength(1)

      const resumeRunId = await approveExecuteInSkill(page, undefined, errors)
      await waitForRunStatus(request, setup.conversationId, resumeRunId, 'completed')
      await waitForArtifact(request, setup.conversationId, REPORT_FILE)
      await waitForArtifact(request, setup.conversationId, NOTES_FILE)
      await expectFinalTextVisible(page)
      await test.step('open the restored subagent details', () =>
        expectRestoredSubagentResult(page))

      await page.setViewportSize(MOBILE_VIEWPORT)
      await expectNoHorizontalOverflow(page)
      await page.setViewportSize(DESKTOP_VIEWPORT)

      const { reportArtifactButton } = await normalizeArtifactList(page, REPORT_FILE, NOTES_FILE)
      const [openedResponse] = await Promise.all([
        page.waitForResponse(
          (response) =>
            response.request().method() === 'POST' &&
            response.url().startsWith(`${API_BASE}/api/artifacts/`) &&
            /^\/api\/artifacts\/[^/]+\/opened$/.test(new URL(response.url()).pathname),
          { timeout: 15_000 },
        ),
        reportArtifactButton.click(),
      ])
      expect(openedResponse.status()).toBe(200)
      const openedArtifact: unknown = await openedResponse.json()
      expect(openedArtifact).toMatchObject({
        display_name: REPORT_FILE,
        conversation_id: setup.conversationId,
        preview_count: 1,
        last_opened_at: expect.any(String),
      })
      await expect(
        page
          .getByRole('complementary')
          .and(page.locator('[data-slot="chat-right-rail"]'))
          .getByText('LangGraph v3 E2E Report'),
      ).toBeVisible({ timeout: 20_000 })
      await page.setViewportSize(MOBILE_VIEWPORT)
      await expectNoHorizontalOverflow(page)
      await page.setViewportSize(DESKTOP_VIEWPORT)

      const tokenButton = page.getByRole('button', { name: /토큰 사용량 보기|Toggle Aria/ }).last()
      await expect(tokenButton).toBeVisible({ timeout: 20_000 })
      await expect(tokenButton).toContainText('165')
      await tokenButton.hover()
      const tokenTooltip = page.getByRole('tooltip').filter({ hasText: /토큰 사용량|Token Usage/ })
      await expect(tokenTooltip).toBeVisible()
      await expect(tokenTooltip).toContainText('120')
      await expect(tokenTooltip).toContainText('45')

      await errors.expectReadyForReload(setup.conversationId)
      await page.reload()
      await expect(page.getByText(FINAL_TEXT).first()).toBeVisible({ timeout: 30_000 })
      const reloadedArtifactRail = page
        .getByRole('complementary')
        .and(page.locator('[data-slot="chat-right-rail"]'))
      const reloadedReportButton = reloadedArtifactRail
        .getByRole('button', { name: new RegExp(REPORT_FILE) })
        .last()
      const reloadedReportHeading = reloadedArtifactRail.getByRole('heading', {
        name: REPORT_FILE,
      })
      const reportArtifactIsOpenOrListed = async (): Promise<boolean> =>
        (await reloadedReportButton.isVisible()) || (await reloadedReportHeading.isVisible())
      if (!(await reportArtifactIsOpenOrListed())) {
        await page.getByRole('button', { name: /파일 패널|Artifacts/ }).click()
      }
      await expect
        .poll(reportArtifactIsOpenOrListed, { timeout: 20_000, intervals: [500, 1000] })
        .toBe(true)
      await test.step('restore the delegated result after a completed conversation reload', () =>
        expectRestoredSubagentResult(page, { conversationId: setup.conversationId, originalRunId }))
      expect(runStartCommands).toHaveLength(1)

      const history = await apiGetJson(
        request,
        `${API_BASE}/api/conversations/${setup.conversationId}/ag-ui/history-page?turns=1`,
      )
      expect(history).toMatchObject({
        history: { messages: expect.arrayContaining([expect.objectContaining({ role: 'user' })]) },
      })

      const share = await apiPostJson(
        request,
        `${API_BASE}/api/conversations/${setup.conversationId}/share`,
        setup.csrfHeaders,
      )
      if (!isRecord(share)) throw new Error('share create did not return an object')
      const anonymous = await browser.newContext({ storageState: { cookies: [], origins: [] } })
      try {
        const publicPage = await anonymous.newPage()
        const conversationRequests: string[] = []
        publicPage.on('request', (outgoing) => {
          const { pathname } = new URL(outgoing.url())
          if (pathname.startsWith('/api/conversations/')) conversationRequests.push(pathname)
        })
        await publicPage.goto(`${FRONTEND}/shared/${stringField(share, 'share_token', 'share')}`)
        await expect(publicPage.getByText(FINAL_TEXT).first()).toBeVisible({ timeout: 20_000 })
        const sharedChildChip = publicPage.getByRole('button', {
          name: setup.childRuntimeName,
          exact: true,
        })
        await expect(sharedChildChip).toBeVisible()
        await expect(publicPage.getByText('E2E subagent scoped result ready.')).toHaveCount(0)
        await expect(publicPage.locator('textarea[data-moldy-composer-input]')).toHaveCount(0)
        await publicPage.reload()
        await expect(publicPage.getByText(FINAL_TEXT).first()).toBeVisible({ timeout: 20_000 })
        await expect(sharedChildChip).toBeVisible()
        expect(conversationRequests).toEqual([])
      } finally {
        await anonymous.close()
      }

      expect(errors.console).toEqual([])
      expect(errors.network).toEqual([])
    } finally {
      await apiDeleteOk(request, `${API_BASE}/api/agents/${setup.parentAgentId}`, setup.csrfHeaders)
      await apiDeleteOk(request, `${API_BASE}/api/agents/${setup.childAgentId}`, setup.csrfHeaders)
    }
  })

  test('stops an active run through the conversation cancel endpoint', async ({
    page,
    request,
    errors,
  }) => {
    test.setTimeout(90_000)
    const setup = await setupLangGraphV3Agent(request)
    const agUiPath = `/api/conversations/${setup.conversationId}/ag-ui/`
    const failedAgUiRequests: {
      pathname: string
      method: string
      errorText: string
      afterCancelClick: boolean
    }[] = []
    let cancelClicked = false
    page.on('requestfailed', (req) => {
      const { pathname } = new URL(req.url())
      const method = req.method()
      const errorText = req.failure()?.errorText ?? 'unknown'
      const canceledRead = isCanceledApiRead({ errorText, method, requestUrl: req.url() }, API_BASE)
      if (pathname.startsWith(agUiPath) && !canceledRead) {
        failedAgUiRequests.push({
          pathname,
          method,
          errorText,
          afterCancelClick: cancelClicked,
        })
      }
    })

    try {
      await page.goto(`/agents/${setup.parentAgentId}/conversations/${setup.conversationId}`)
      await sendMessage(page, 'E2E_SLOW_STREAM')

      const runId = await waitForActiveRun(request, setup.conversationId)
      const cancelResponsePromise = page.waitForResponse(
        (response) =>
          response.request().method() === 'POST' &&
          response
            .url()
            .includes(`/api/conversations/${setup.conversationId}/runs/${runId}/cancel`),
      )

      cancelClicked = true
      await page.locator('[data-moldy-stop-button="true"]').click()
      const cancelResponse = await cancelResponsePromise
      expect(cancelResponse.ok()).toBeTruthy()

      await waitForRunStatus(request, setup.conversationId, runId, 'canceled')
      await expect(page.locator(`[data-moldy-run-spinner="${setup.conversationId}"]`)).toBeHidden({
        timeout: 10_000,
      })

      expect(errors.console).toEqual([])
      for (const failure of failedAgUiRequests) {
        expect(failure).toEqual({
          pathname: `${agUiPath}runs`,
          method: 'POST',
          errorText: 'net::ERR_ABORTED',
          afterCancelClick: true,
        })
      }
      const networkErrors = errors.network
      const detachedAfterCancel =
        failedAgUiRequests.length === 1 && networkErrors.includes('api_request_abort')
      expect(networkErrors).toEqual(detachedAfterCancel ? ['api_request_abort'] : [])
    } finally {
      await apiDeleteOk(request, `${API_BASE}/api/agents/${setup.parentAgentId}`, setup.csrfHeaders)
      await apiDeleteOk(request, `${API_BASE}/api/agents/${setup.childAgentId}`, setup.csrfHeaders)
    }
  })
})
