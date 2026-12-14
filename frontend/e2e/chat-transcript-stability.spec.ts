import type { Locator, Page, Request } from '@playwright/test'
import { API_BASE, apiDeleteOk, apiGetJson, expect, test } from './fixtures'
import { setFailurePhase } from './helpers/failure-phase-diagnostic'
import {
  sendMessage,
  sendMessageForRun,
  setupLangGraphV3Agent,
  waitForRunStatus,
} from './langgraph-v3-helpers'
import { waitForAgUiStart } from './helpers/ag-ui-run-receipt'
import { readAgUiSnapshot } from './helpers/chat-history-evidence'

const FRONTEND =
  process.env.E2E_BASE_URL ?? `http://localhost:${process.env.E2E_FRONTEND_PORT ?? '3000'}`
const ASK_USER_FINAL_TEXT = 'E2E ask_user fruit selection received.'
const RICH_OUTPUT_PROMPT =
  '체크리스트, 표, TypeScript 코드, 수식, 이미지, 링크, 인용문, Mermaid 다이어그램을 모두 포함해서 채팅 출력 예시를 보여줘'
const RICH_OUTPUT_TITLE = 'E2E rich output contract'
const RICH_OUTPUT_IMAGE_ALT = 'E2E rich output image'
const RICH_OUTPUT_REFERENCE_URL = 'https://example.com/e2e-chat-rich-output'
const DRAFT_TO_CONVERSATION_URL = /\/agents\/[^/]+\/conversations\/([0-9a-f-]{36})$/

type TranscriptStabilityWindow = Window & {
  __moldyAskUserActivityMaxRows?: number
  __moldyAskUserActivityObserver?: MutationObserver
  __moldyAskUserActivitySnapshots?: string[]
  __moldyAskUserPromptObserver?: MutationObserver
  __moldyAskUserPromptReadyAt?: number
  __moldyAskUserPromptDisappearances?: string[]
}

async function installAskUserActivityObserver(page: Page): Promise<void> {
  await page.evaluate(() => {
    const observedWindow = window as TranscriptStabilityWindow
    observedWindow.__moldyAskUserActivityObserver?.disconnect()
    observedWindow.__moldyAskUserActivityMaxRows = 0
    observedWindow.__moldyAskUserActivitySnapshots = []

    const check = () => {
      const main = document.querySelector('main')
      if (!(main instanceof HTMLElement)) return

      const rows = Array.from(
        main.querySelectorAll('[data-testid="run-activity-strip"] [data-kind="tool"]'),
      ).filter((element) => (element.textContent ?? '').includes('ask_user 실행 중'))
      const count = rows.length
      const previous = observedWindow.__moldyAskUserActivityMaxRows ?? 0
      if (count > previous) {
        observedWindow.__moldyAskUserActivityMaxRows = count
        observedWindow.__moldyAskUserActivitySnapshots?.push(main.innerText.slice(0, 1000))
      }
    }

    const observer = new MutationObserver(check)
    observer.observe(document.body, { childList: true, subtree: true, characterData: true })
    observedWindow.__moldyAskUserActivityObserver = observer
    check()
  })
}

async function expectAskUserActivityNotDuplicated(page: Page): Promise<void> {
  const result = await page.evaluate(() => {
    const observedWindow = window as TranscriptStabilityWindow
    return {
      maxRows: observedWindow.__moldyAskUserActivityMaxRows ?? 0,
      snapshots: observedWindow.__moldyAskUserActivitySnapshots ?? [],
    }
  })
  expect(
    result.maxRows,
    `ask_user activity rows duplicated:\n${result.snapshots.join('\n---\n')}`,
  ).toBeLessThanOrEqual(1)
}

async function installUserPromptStabilityObserver(page: Page, prompt: string): Promise<void> {
  await page.evaluate((expectedPrompt) => {
    const observedWindow = window as TranscriptStabilityWindow
    observedWindow.__moldyAskUserPromptObserver?.disconnect()
    observedWindow.__moldyAskUserPromptReadyAt = undefined
    observedWindow.__moldyAskUserPromptDisappearances = []

    const check = () => {
      const main = document.querySelector('main')
      if (!(main instanceof HTMLElement)) return

      const promptVisible = Array.from(
        main.querySelectorAll('[data-moldy-message-role="user"]'),
      ).some((element) => (element.textContent ?? '').includes(expectedPrompt))
      if (promptVisible) {
        observedWindow.__moldyAskUserPromptReadyAt ??= performance.now()
        return
      }

      if (typeof observedWindow.__moldyAskUserPromptReadyAt === 'number') {
        observedWindow.__moldyAskUserPromptDisappearances?.push(main.innerText.slice(0, 1000))
      }
    }

    const observer = new MutationObserver(check)
    observer.observe(document.body, { childList: true, subtree: true, characterData: true })
    observedWindow.__moldyAskUserPromptObserver = observer
    check()
  }, prompt)
}

async function expectNoUserPromptDisappearance(page: Page): Promise<void> {
  await page.waitForFunction(
    () => {
      const observedWindow = window as TranscriptStabilityWindow
      return typeof observedWindow.__moldyAskUserPromptReadyAt === 'number'
    },
    undefined,
    { timeout: 30_000, polling: 100 },
  )

  const disappearances = await page.evaluate(() => {
    const observedWindow = window as TranscriptStabilityWindow
    return observedWindow.__moldyAskUserPromptDisappearances ?? []
  })
  expect(
    disappearances,
    `user prompt disappeared while ask_user rendered:\n${disappearances.join('\n---\n')}`,
  ).toEqual([])
}

async function expectImageLoaded(image: Locator): Promise<void> {
  await expect
    .poll(
      async () =>
        image.evaluate((element) => {
          if (!(element instanceof HTMLImageElement) || !element.isConnected) return false
          element.scrollIntoView({ block: 'nearest' })
          return element.complete && element.naturalWidth > 0 && element.naturalHeight > 0
        }),
      { timeout: 20_000, intervals: [100, 250, 500] },
    )
    .toBe(true)
  await expect(image).toBeVisible()
}

async function expectRichOutputRendered(page: Page): Promise<void> {
  const assistantMessage = page
    .locator('[data-moldy-message-role="assistant"]')
    .filter({ hasText: RICH_OUTPUT_TITLE })
    .last()

  await expect(assistantMessage).toBeVisible({ timeout: 30_000 })
  await expect(assistantMessage.getByText(RICH_OUTPUT_TITLE)).toBeVisible()
  await expect(assistantMessage.getByText('E2E checklist item')).toBeVisible()
  await expect(
    assistantMessage.locator('code').filter({ hasText: 'e2e_inline_code' }),
  ).toBeVisible()
  await expect(assistantMessage.getByRole('table')).toBeVisible()
  await expect(assistantMessage.getByText('E2E table cell')).toBeVisible()
  await expect(assistantMessage.locator('pre').filter({ hasText: 'e2eRichOutput' })).toBeVisible()
  await expect(assistantMessage.locator('.code-block-header button')).toBeVisible()
  await expect(assistantMessage.locator('.katex').first()).toBeVisible()
  await expectImageLoaded(assistantMessage.getByRole('img', { name: RICH_OUTPUT_IMAGE_ALT }))
  await expect(assistantMessage.getByRole('link', { name: 'E2E reference link' })).toHaveAttribute(
    'href',
    RICH_OUTPUT_REFERENCE_URL,
  )
  await expect(assistantMessage.getByText('E2E blockquote remains rendered.')).toBeVisible()
  await expect(assistantMessage.getByText('E2E Mermaid Rendered')).toBeVisible({
    timeout: 30_000,
  })
}

test.describe('Chat transcript stability QA bundle', () => {
  test.skip(process.env.PW_SKIP_BACKEND === '1', 'Requires the FastAPI backend')


  test('shows one ask_user card and keeps the user prompt visible through draft promotion', async ({
    page,
    request,
    errors,
  }, testInfo) => {
    test.setTimeout(120_000)
    setFailurePhase(testInfo.annotations, 'setup_agent')
    const setup = await setupLangGraphV3Agent(request)
    const prompt = '사과, 포도, 배 중에 하나 선택하는 ask user 해줘'
    let bodySucceeded = false

    try {
      setFailurePhase(testInfo.annotations, 'open_draft')
      await page.goto(`${FRONTEND}/agents/${setup.parentAgentId}/conversations/new`)
      setFailurePhase(testInfo.annotations, 'verify_draft_route')
      await expect(page).toHaveURL(new RegExp(`/agents/${setup.parentAgentId}/conversations/new$`))
      setFailurePhase(testInfo.annotations, 'install_prompt_observer')
      await installUserPromptStabilityObserver(page, prompt)

      setFailurePhase(testInfo.annotations, 'submit_prompt')
      const acceptedRun = await waitForAgUiStart(page, () =>
        sendMessage(page, prompt),
      )
      setFailurePhase(testInfo.annotations, 'wait_draft_promotion')
      await expect(page).toHaveURL(DRAFT_TO_CONVERSATION_URL, { timeout: 30_000 })
      const promotedConversationId = new URL(page.url()).pathname.match(
        DRAFT_TO_CONVERSATION_URL,
      )?.[1]
      if (!promotedConversationId) {
        throw new Error('Draft promotion did not produce a conversation id')
      }
      expect(promotedConversationId).toBe(acceptedRun.conversationId)
      await waitForRunStatus(request, acceptedRun.conversationId, acceptedRun.runId, 'interrupted')
      setFailurePhase(testInfo.annotations, 'wait_prompt')
      await expect(
        page.locator('[data-moldy-message-role="user"]').filter({ hasText: prompt }),
      ).toBeVisible({ timeout: 30_000 })

      const askUserCards = page.locator('[data-tool-ui-id]').filter({ hasText: '🍎 사과' })
      setFailurePhase(testInfo.annotations, 'wait_ask_user_card')
      await expect(askUserCards).toHaveCount(1, { timeout: 30_000 })
      await expect(askUserCards.first().getByText('어떤 과일이 좋아요?')).toBeVisible()
      const snapshot = await readAgUiSnapshot(request, acceptedRun.conversationId)
      const savedTool = snapshot.messages.flatMap((message) =>
        message.role === 'assistant'
          ? (message.toolCalls ?? [])
              .filter((call) => call.function.name === 'ask_user')
              .map((call) => ({ messageId: message.id, callId: call.id }))
          : [],
      )
      expect(savedTool).toHaveLength(1)
      const [askUser] = savedTool
      const link = snapshot.links.find((link) => link.messageId === askUser.messageId)
      const renderedId = typeof link?.uiMessageId === 'string' ? link.uiMessageId : askUser.messageId
      await expect(askUserCards.first()).toHaveAttribute('data-tool-ui-id', askUser.callId, {
        timeout: 30_000,
      })
      await expect(
        page
          .locator('[data-moldy-message-role="assistant"]')
          .filter({ has: askUserCards.first() }),
      ).toHaveAttribute('data-moldy-message-id', renderedId, { timeout: 30_000 })
      setFailurePhase(testInfo.annotations, 'verify_prompt_stability')
      await expectNoUserPromptDisappearance(page)

      const askUserCard = askUserCards.first()
      setFailurePhase(testInfo.annotations, 'select_option')
      const selectedOption = askUserCard.getByRole('option', { name: /사과/ })
      await expect(selectedOption).toBeEnabled()
      await selectedOption.click()
      await expect(selectedOption).toHaveAttribute('aria-selected', 'true')
      await expect(selectedOption).toBeEnabled()
      setFailurePhase(testInfo.annotations, 'submit_decision')
      const confirmButton = askUserCard.getByRole('button', { name: /선택 확인|Confirm/ })
      await expect(confirmButton).toBeVisible()
      await expect(confirmButton).toBeEnabled()
      await confirmButton.click({ timeout: 10_000 })

      setFailurePhase(testInfo.annotations, 'wait_final_response')
      await expect(page.getByText(ASK_USER_FINAL_TEXT)).toBeVisible({ timeout: 60_000 })
      setFailurePhase(testInfo.annotations, 'verify_final_prompt')
      await expect(
        page.locator('[data-moldy-message-role="user"]').filter({ hasText: prompt }),
      ).toBeVisible()
      setFailurePhase(testInfo.annotations, 'verify_error_collectors')
      expect(errors.console).toEqual([])
      expect(errors.network).toEqual([])
      bodySucceeded = true
    } finally {
      if (bodySucceeded) {
        setFailurePhase(testInfo.annotations, 'cleanup_parent_agent')
      }
      await apiDeleteOk(request, `${API_BASE}/api/agents/${setup.parentAgentId}`, setup.csrfHeaders)
      if (bodySucceeded) {
        setFailurePhase(testInfo.annotations, 'cleanup_child_agent')
      }
      await apiDeleteOk(request, `${API_BASE}/api/agents/${setup.childAgentId}`, setup.csrfHeaders)
      if (bodySucceeded) {
        setFailurePhase(testInfo.annotations, 'complete')
      }
    }
  })

  test('keeps one third-turn ask_user card after earlier chat turns', async ({
    page,
    request,
    errors,
  }) => {
    test.setTimeout(150_000)
    const setup = await setupLangGraphV3Agent(request)
    const firstPrompt = '안녕?'
    const secondPrompt = '반가워'
    const askUserPrompt = '사과, 배, 포도 중에 하나 선택하는 ask user 해줘'

    try {
      await page.goto(`${FRONTEND}/agents/${setup.parentAgentId}/conversations/new`)

      const firstRun = await waitForAgUiStart(page, () =>
        sendMessage(page, firstPrompt),
      )
      await expect(page).toHaveURL(DRAFT_TO_CONVERSATION_URL, { timeout: 30_000 })
      await waitForRunStatus(request, firstRun.conversationId, firstRun.runId, 'completed')
      await expect(page.getByText('E2E scripted document model is ready.').last()).toBeVisible({
        timeout: 30_000,
      })

      const conversationPath = `/api/conversations/${firstRun.conversationId}`
      const receipts: Request[] = []
      page.on('request', (entry) => {
        if (entry.method() === 'POST' && new URL(entry.url()).pathname === `${conversationPath}/read`) {
          receipts.push(entry)
        }
      })
      const secondRunId = await sendMessageForRun(page, firstRun.conversationId, secondPrompt)
      await waitForRunStatus(request, firstRun.conversationId, secondRunId, 'completed')
      await expect(
        page.locator('[data-moldy-message-role="user"]').filter({ hasText: secondPrompt }),
      ).toBeVisible({ timeout: 30_000 })
      await expect(
        page.getByText('E2E scripted document model is ready.', { exact: true }),
      ).toHaveCount(2, { timeout: 30_000 })

      await installUserPromptStabilityObserver(page, askUserPrompt)
      await installAskUserActivityObserver(page)
      await sendMessage(page, askUserPrompt)

      await expect(
        page.locator('[data-moldy-message-role="user"]').filter({ hasText: askUserPrompt }),
      ).toBeVisible({ timeout: 30_000 })
      const askUserCards = page.locator('[data-tool-ui-id]').filter({ hasText: '🍎 사과' })
      await expect(askUserCards).toHaveCount(1, { timeout: 45_000 })
      await expect(page.getByText('네, 골라봐요!').last()).toBeVisible()
      await expect(askUserCards.first().getByText('어떤 과일이 좋아요?')).toBeVisible()
      await expectNoUserPromptDisappearance(page)
      await expectAskUserActivityNotDuplicated(page)
      await expect(page.getByText('ask_user 실행 중')).toHaveCount(0)

      // The UI can acknowledge both completed replies with one request.
      await expect.poll(() => apiGetJson(request, `${API_BASE}${conversationPath}`)).toMatchObject({
        id: firstRun.conversationId,
        unread_count: 0,
      })
      expect(receipts.length).toBeGreaterThan(0)
      for (const receipt of receipts) {
        const read = await receipt.response()
        expect(read?.status()).toBe(200)
        expect(await read?.json()).toMatchObject({ id: firstRun.conversationId, unread_count: 0 })
      }
      const conversationUrl = page.url()
      await page.reload()
      await expect(page).toHaveURL(conversationUrl)
      const hydratedAskUserCards = page.locator('[data-tool-ui-id]').filter({ hasText: '🍎 사과' })
      await expect(hydratedAskUserCards).toHaveCount(1, { timeout: 45_000 })
      await expect(hydratedAskUserCards.first().getByText('어떤 과일이 좋아요?')).toBeVisible()
      await expect(
        page.locator('[data-moldy-message-role="user"]').filter({ hasText: askUserPrompt }),
      ).toBeVisible()
      await expect(page.getByText(/Tool call ask_user|선택 창이 취소/)).toHaveCount(0)

      expect(errors.console).toEqual([])
      expect(errors.network).toEqual([])
    } finally {
      await apiDeleteOk(request, `${API_BASE}/api/agents/${setup.parentAgentId}`, setup.csrfHeaders)
      await apiDeleteOk(request, `${API_BASE}/api/agents/${setup.childAgentId}`, setup.csrfHeaders)
    }
  })

  test('renders rich assistant outputs without losing the user prompt', async ({
    page,
    request,
    errors,
  }) => {
    test.setTimeout(120_000)
    const setup = await setupLangGraphV3Agent(request)

    try {
      await page.goto(
        `${FRONTEND}/agents/${setup.parentAgentId}/conversations/${setup.conversationId}`,
      )
      await installUserPromptStabilityObserver(page, RICH_OUTPUT_PROMPT)

      const conversationPath = `/api/conversations/${setup.conversationId}`
      const [read, runId] = await Promise.all([
        page.waitForResponse(
          (response) =>
            response.request().method() === 'POST' &&
            new URL(response.url()).pathname === `${conversationPath}/read`,
        ),
        sendMessageForRun(page, setup.conversationId, RICH_OUTPUT_PROMPT),
      ])
      expect(read.status()).toBe(200)
      expect(await read.json()).toMatchObject({ id: setup.conversationId, unread_count: 0 })
      await waitForRunStatus(request, setup.conversationId, runId, 'completed')
      await expect(
        page.locator('[data-moldy-message-role="user"]').filter({ hasText: RICH_OUTPUT_PROMPT }),
      ).toBeVisible({ timeout: 30_000 })
      await expectRichOutputRendered(page)
      await expectNoUserPromptDisappearance(page)
      expect(errors.console).toEqual([])
      expect(errors.network).toEqual([])

      const conversationUrl = page.url()
      await page.reload()
      await expect(page).toHaveURL(conversationUrl)
      await expect(
        page.locator('[data-moldy-message-role="user"]').filter({ hasText: RICH_OUTPUT_PROMPT }),
      ).toBeVisible({ timeout: 30_000 })
      await expectRichOutputRendered(page)
      expect(await apiGetJson(request, `${API_BASE}${conversationPath}`)).toMatchObject({
        id: setup.conversationId,
        unread_count: 0,
      })

      expect(errors.console).toEqual([])
      expect(errors.network).toEqual([])
    } finally {
      await apiDeleteOk(request, `${API_BASE}/api/agents/${setup.parentAgentId}`, setup.csrfHeaders)
      await apiDeleteOk(request, `${API_BASE}/api/agents/${setup.childAgentId}`, setup.csrfHeaders)
    }
  })
})
