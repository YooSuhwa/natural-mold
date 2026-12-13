import type { MessagesEnvelope } from '../src/lib/types'
import { readAgUiSnapshot, snapshotToolCalls } from './helpers/chat-history-evidence'
import { recordFailureUiEvidence } from './helpers/failure-ui-evidence'
import { API_BASE, apiDeleteOk, apiGetJson, expect, test } from './fixtures'
import {
  expectNoUserTextFlicker,
  installUserTextStabilityObserver,
} from './helpers/stability-observers'
import { approveExecuteInSkill, sendMessage, setupLangGraphV3Agent, waitForRunStatus } from './langgraph-v3-helpers'
import { acceptedPhysicalRun, readAgUiRunInput } from './helpers/ag-ui-run-receipt'

test.describe('Chat streaming render integrity', () => {
  test.skip(process.env.PW_SKIP_BACKEND === '1', 'Requires the FastAPI backend')


  test('streams text with stable user prompt, no duplicate bubble, and witty loading that clears', async ({
    page,
    request,
    errors,
  }) => {
    test.setTimeout(120_000)
    const setup = await setupLangGraphV3Agent(request)
    const wittyLoading = page.locator('[data-moldy-witty-loading="true"]')
    const userBubbles = page.locator('[data-moldy-message-role="user"]')
    const FINAL_TEXT = 'E2E slow stream completed after detached navigation.'

    try {
      await page.goto(`/agents/${setup.parentAgentId}/conversations/${setup.conversationId}`)
      const prompt = 'E2E_SLOW_STREAM 렌더 무결성 확인'
      await sendMessage(page, prompt)

      await expect(userBubbles).toHaveCount(1, { timeout: 15_000 })

      await expect(wittyLoading).toBeVisible({ timeout: 15_000 })

      await installUserTextStabilityObserver(page, [prompt])
      await expect(page.getByText(FINAL_TEXT)).toBeVisible({ timeout: 30_000 })
      await expectNoUserTextFlicker(page, 1500)

      await expect(userBubbles).toHaveCount(1)

      await expect(wittyLoading).toHaveCount(0, { timeout: 15_000 })

      expect(errors.console, 'console errors during stream').toEqual([])
    } finally {
      await apiDeleteOk(request, `${API_BASE}/api/agents/${setup.parentAgentId}`, setup.csrfHeaders)
      await apiDeleteOk(request, `${API_BASE}/api/agents/${setup.childAgentId}`, setup.csrfHeaders)
    }
  })

  test('renders exactly one HITL approval card (no duplicate) that resolves on approve', async ({
    page,
    request,
    errors,
  }) => {
    test.setTimeout(120_000)
    const setup = await setupLangGraphV3Agent(request)
    const approveButton = page.locator('[data-testid="approval-approve-button"]')
    const userBubbles = page.locator('[data-moldy-message-role="user"]')

    try {
      await page.goto(`/agents/${setup.parentAgentId}/conversations/${setup.conversationId}`)
      const prompt = 'E2E_HITL_APPROVAL 승인 카드 무결성'
      await sendMessage(page, prompt)

      await expect(page.getByText('승인이 필요합니다').last()).toBeVisible({ timeout: 30_000 })
      await expect(page.getByTestId('approval-action-0').getByText('문서 만들기', { exact: true })).toBeVisible({ timeout: 15_000 })
      await expect(approveButton).toHaveCount(1)

      await installUserTextStabilityObserver(page, [prompt])
      await expectNoUserTextFlicker(page, 1000)

      await approveExecuteInSkill(page)
      await expect(approveButton).toHaveCount(0, { timeout: 30_000 })
      await expect(userBubbles).toHaveCount(1)

      expect(errors.console, 'console errors during HITL approval').toEqual([])
    } finally {
      await apiDeleteOk(request, `${API_BASE}/api/agents/${setup.parentAgentId}`, setup.csrfHeaders)
      await apiDeleteOk(request, `${API_BASE}/api/agents/${setup.childAgentId}`, setup.csrfHeaders)
    }
  })

  test('groups N consecutive same-tool calls into one container, keeps the different tool separate', async ({
    page,
    request,
    errors,
  }) => {
    test.setTimeout(180_000)
    const setup = await setupLangGraphV3Agent(request)

    const GROUPED_TOOL = '현재 시각 확인'
    const GROUPED_COUNT = 3
    const SEPARATE_TOOL = '날짜 계산'
    const FINAL_TEXT = 'E2E tool group rendering complete.'
    const COUNT_META = `${GROUPED_COUNT}회`

    const userBubbles = page.locator('[data-moldy-message-role="user"]')
    const groupContainer = page.locator('.moldy-tool-pill').filter({ hasText: COUNT_META })
    const separatePill = page
      .locator('.moldy-tool-pill')
      .filter({ hasText: SEPARATE_TOOL })
      .filter({ hasNotText: COUNT_META })

    try {
      await page.goto(`/agents/${setup.parentAgentId}/conversations/${setup.conversationId}`, {
        waitUntil: 'domcontentloaded',
      })
      const prompt = 'E2E_TOOL_GROUP 그룹 렌더 확인'
      await sendMessage(page, prompt)

      await expect(page.getByText(FINAL_TEXT).last()).toBeVisible({ timeout: 60_000 })

      await expect(groupContainer).toHaveCount(1, { timeout: 15_000 })
      await expect(groupContainer).toContainText(GROUPED_TOOL)
      await expect(groupContainer).toContainText(COUNT_META)
      await expect(page.getByText(COUNT_META)).toHaveCount(1)

      await expect(separatePill).toHaveCount(1, { timeout: 15_000 })
      await expect(separatePill).toContainText(SEPARATE_TOOL)
      await expect(groupContainer.locator('.moldy-tool-pill')).toHaveCount(0)

      const groupToggle = groupContainer.getByRole('button', { name: '펼치기' })
      await expect(groupToggle).toHaveCount(1)
      await expect(groupToggle).toHaveAttribute('aria-expanded', 'false')

      await groupToggle.click()
      await expect(groupContainer.locator('.moldy-tool-pill')).toHaveCount(GROUPED_COUNT, {
        timeout: 10_000,
      })

      await expect(userBubbles).toHaveCount(1)
      expect(errors.console, 'console errors during tool grouping').toEqual([])
    } finally {
      await apiDeleteOk(request, `${API_BASE}/api/agents/${setup.parentAgentId}`, setup.csrfHeaders)
      await apiDeleteOk(request, `${API_BASE}/api/agents/${setup.childAgentId}`, setup.csrfHeaders)
    }
  })

  test('collapses a search-tool group into one container with a source aggregate (domain badges + 출처 N개)', async ({
    page,
    request,
    errors,
  }) => {
    test.setTimeout(180_000)
    const setup = await setupLangGraphV3Agent(request)

    const GROUPED_COUNT = 3
    const SOURCE_COUNT = 9
    const SEARCH_LABEL = '웹 검색'
    const FINAL_TEXT = 'E2E search group rendering complete.'
    const COUNT_META = `${GROUPED_COUNT}회`
    const SOURCE_META = `출처 ${SOURCE_COUNT}개`
    const RANK_ONE_DOMAIN = 'react.dev'
    const ALL_DOMAINS = [
      'react.dev',
      'vercel.com',
      'nextjs.org',
      'typescriptlang.org',
      'developer.mozilla.org',
    ]

    const userBubbles = page.locator('[data-moldy-message-role="user"]')
    const groupContainer = page.locator('.moldy-tool-pill').filter({ hasText: COUNT_META })

    try {
      await page.goto(`/agents/${setup.parentAgentId}/conversations/${setup.conversationId}`, {
        waitUntil: 'domcontentloaded',
      })
      const prompt = 'E2E_SEARCH_GROUP 검색 그룹 렌더 확인'
      await sendMessage(page, prompt)

      await expect(page.getByText(FINAL_TEXT).last()).toBeVisible({ timeout: 60_000 })

      await expect(groupContainer).toHaveCount(1, { timeout: 15_000 })
      await expect(groupContainer).toContainText(SEARCH_LABEL)
      await expect(groupContainer).toContainText(COUNT_META)
      await expect(page.getByText(COUNT_META)).toHaveCount(1)

      await expect(groupContainer).toContainText(SOURCE_META)
      await expect(page.getByText(SOURCE_META)).toHaveCount(1)
      const badges = groupContainer.locator('.moldy-avatar-chip[title]')
      await expect(badges).toHaveCount(3)
      const badgeTitles = await badges.evaluateAll((els) =>
        els.map((el) => el.getAttribute('title')),
      )
      expect(badgeTitles).toContain(RANK_ONE_DOMAIN)
      for (const title of badgeTitles) {
        expect(ALL_DOMAINS).toContain(title)
      }

      const groupToggle = groupContainer.getByRole('button', { name: '펼치기' }).first()
      await expect(groupToggle).toHaveAttribute('aria-expanded', 'false')

      await groupToggle.click()
      await expect(groupContainer.locator('.moldy-tool-pill')).toHaveCount(GROUPED_COUNT, {
        timeout: 10_000,
      })
      for (const query of ['react routing', 'react hooks', 'typescript generics']) {
        await expect(groupContainer.getByText(`"${query}"`)).toHaveCount(1)
      }

      await expect(userBubbles).toHaveCount(1)
      expect(errors.console, 'console errors during search grouping').toEqual([])
    } finally {
      await apiDeleteOk(request, `${API_BASE}/api/agents/${setup.parentAgentId}`, setup.csrfHeaders)
      await apiDeleteOk(request, `${API_BASE}/api/agents/${setup.childAgentId}`, setup.csrfHeaders)
    }
  })

  test('pages through a multi-action HITL batch and resumes once after approving both', async ({
    page,
    request,
    errors,
  }) => {
    test.setTimeout(150_000)
    const setup = await setupLangGraphV3Agent(request)
    const FINAL_TEXT_PARTIAL = '문서 파일 생성이 완료'
    const cards = page.locator('[data-testid^="approval-action-"]')
    const approveButtons = page.locator('[data-testid="approval-approve-button"]')
    const userBubbles = page.locator('[data-moldy-message-role="user"]')

    const resumeCommands: NonNullable<ReturnType<typeof readAgUiRunInput>>[] = []
    page.on('request', (req) => {
      const input = readAgUiRunInput(req, setup.conversationId)
      if (input?.resume?.length) resumeCommands.push(input)
    })

    const approveCard = async (index: number) => {
      const card = page.getByTestId(`approval-action-${index}`)
      await expect(card).toBeVisible({ timeout: 15_000 })
      const approve = card.getByTestId('approval-approve-button')
      await expect(approve).toBeEnabled({ timeout: 10_000 })
      await approve.click()
    }

    try {
      await page.goto(`/agents/${setup.parentAgentId}/conversations/${setup.conversationId}`)
      const prompt = 'E2E_HITL_MULTI 멀티 승인 카드 무결성'
      await sendMessage(page, prompt)

      await expect(page.getByText('승인 대기 2건').first()).toBeVisible({ timeout: 30_000 })
      await expect(cards).toHaveCount(2, { timeout: 15_000 })
      await expect(approveButtons).toHaveCount(2)
      await expect(page.getByTestId('approval-action-0')).toBeVisible()
      await expect(page.getByTestId('approval-action-1')).toBeHidden()

      await expect(page.getByTestId('approval-action-0')).toHaveAttribute(
        'data-hitl-total-actions',
        '2',
      )
      await expect(page.getByTestId('approval-action-1')).toHaveAttribute(
        'data-hitl-total-actions',
        '2',
      )
      await expect(
        page.getByTestId('approval-action-0').getByText('문서 만들기', { exact: true }),
      ).toBeVisible()
      await expect(
        page.getByTestId('approval-action-1').getByText('문서 만들기', { exact: true }),
      ).toBeHidden()
      await expect(userBubbles).toHaveCount(1, { timeout: 15_000 })

      await installUserTextStabilityObserver(page, [prompt])
      await expectNoUserTextFlicker(page, 1000)

      await approveCard(0)
      await expect(cards).toHaveCount(2, { timeout: 15_000 })
      await expect(page.getByTestId('approval-action-0')).toBeHidden()
      await expect(page.getByTestId('approval-action-1')).toBeVisible()
      await expect(page.getByText('승인 대기 1건').first()).toBeVisible()
      await expect(
        page.getByTestId('approval-action-0').getByTestId('approval-approve-button'),
      ).toHaveCount(0)
      await expect(
        page.getByTestId('approval-action-1').getByTestId('approval-approve-button'),
      ).toBeEnabled()
      await expect(approveButtons).toHaveCount(1)
      await expect(page.getByText(FINAL_TEXT_PARTIAL)).toHaveCount(0)
      expect(resumeCommands, 'resume must not fire after only one of two approvals').toEqual([])

      await approveCard(1)
      await expect(page.getByRole('button', { name: '1번 선택 바꾸기' })).toBeVisible()
      await expect(page.getByRole('button', { name: '2번 선택 바꾸기' })).toBeVisible()
      expect(resumeCommands, 'nothing is sent before explicit confirmation').toEqual([])
      const continuation = page.waitForResponse(
        (response) => Boolean(readAgUiRunInput(response.request(), setup.conversationId)?.resume?.length),
        { timeout: 60_000 },
      )
      await page.getByRole('button', { name: '결정 보내기', exact: true }).click()
      const physical = await acceptedPhysicalRun(request, await continuation)
      await waitForRunStatus(request, setup.conversationId, physical, 'completed')
      const persisted = (await apiGetJson(
        request,
        `${API_BASE}/api/conversations/${setup.conversationId}/messages`,
      )) as MessagesEnvelope
      const persistedCallIds = new Set(
        persisted.messages
          .flatMap((message) => message.tool_calls ?? [])
          .filter((call) => call.name === 'execute_in_skill')
          .map((call) => call.id),
      )
      expect(persistedCallIds).toEqual(new Set(['call_e2e_hitl_multi_0', 'call_e2e_hitl_multi_1']))
      await expect(approveButtons).toHaveCount(0, { timeout: 30_000 })
      await expect(page.getByText(FINAL_TEXT_PARTIAL).last()).toBeVisible({ timeout: 60_000 })
      const toolGroup = page.getByRole('button', { name: '스킬 실행 2회', exact: true })
      await expect(
        page.getByText('모든 액션을 결정했습니다', { exact: true }).or(toolGroup).first(),
      ).toBeVisible()
      await page.reload()
      await expect(toolGroup).toBeVisible({ timeout: 30_000 })
      const snapshot = await readAgUiSnapshot(request, setup.conversationId)
      const calls = snapshotToolCalls(snapshot.messages).filter(
        (call) => call.function.name === 'execute_in_skill',
      )
      expect(calls).toHaveLength(2)
      expect(new Set(calls.map((call) => call.id)).size).toBe(2)
      expect(snapshot.raw.approvalDecisions).toHaveLength(2)
      expect(snapshot.raw.approvalDecisions).toEqual(expect.arrayContaining(
        calls.map((call, actionIndex) =>
          expect.objectContaining({ toolCallId: call.id, actionIndex, decision: 'approve' }),
        ),
      ))
      await toolGroup.click()
      const decisions = page.getByText('승인됨', { exact: true })
      await expect(decisions).toHaveCount(2)
      await expect(decisions.first()).toBeVisible()
      await expect(decisions.last()).toBeVisible()
      await expect(approveButtons).toHaveCount(0)
      await expect(userBubbles).toHaveCount(1)
      expect(resumeCommands, 'exactly one batched resume for both actions').toHaveLength(1)
      expect(resumeCommands[0]).toMatchObject({
        resume: [{
          status: 'resolved',
          payload: { decisions: [{ type: 'approve' }, { type: 'approve' }] },
        }],
      })

      expect(errors.console, 'console errors during multi-action HITL').toEqual([])
    } catch (error) {
      await recordFailureUiEvidence(page, test.info())
      throw error
    } finally {
      await apiDeleteOk(request, `${API_BASE}/api/agents/${setup.parentAgentId}`, setup.csrfHeaders)
      await apiDeleteOk(request, `${API_BASE}/api/agents/${setup.childAgentId}`, setup.csrfHeaders)
    }
  })
})
