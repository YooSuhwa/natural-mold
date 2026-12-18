import {
  acceptedPhysicalRun,
  readAgUiRunInput,
  waitForAgUiStart,
} from './helpers/ag-ui-run-receipt'
import { scriptedModelId } from './helpers/scripted-model'
import type { APIRequestContext, Page } from '@playwright/test'
import {
  API_BASE,
  apiDeleteOk,
  apiGetJson,
  apiJson,
  apiPostJson,
  expect,
  isRecord,
  loginApi,
  test,
  type CsrfHeaders,
} from './fixtures'
import {
  FINAL_TEXT,
  approveExecuteInSkill,
  expectDelegatedPlan,
  expectPlainScriptedReply,
  records,
  sendMessage,
  sendMessageForRun,
  setupLangGraphV3Agent,
  stringField,
  waitForAcceptedRunStart,
  waitForActiveRun,
  waitForArtifact,
  waitForRunStatus,
} from './langgraph-v3-helpers'
import { waitForThreadStateText } from './langgraph-v3-state-helpers'

const SECRET_TOOL_ARGS_REQUEST = 'secret_tool_arg=true'
const SECRET_TOOL_ARG_VALUE = 'moldy-e2e-secret-token-should-not-persist'
const TOKEN_USAGE_MARKER = 'E2E_TOKEN_USAGE_STREAM'
const TOKEN_USAGE_RESPONSE = 'E2E token usage isolated conversation response.'
const SLOW_STREAM_RESPONSE = 'E2E slow stream completed after detached navigation.'
const REPORT_FILE = 'moldy-langgraph-v3-report.md'

interface ScriptedAgentSetup {
  readonly agentId: string
  readonly csrfHeaders: CsrfHeaders
}

interface MessageRow {
  readonly role: string
  readonly content: string
  readonly branchIndex: number | null
  readonly branchTotal: number | null
  readonly siblingCheckpointIds: readonly string[]
}

async function createScriptedAgent(
  request: APIRequestContext,
  name: string,
): Promise<ScriptedAgentSetup> {
  const csrfHeaders = await loginApi(request)
  const agent = await apiPostJson(request, `${API_BASE}/api/agents`, csrfHeaders, {
    name,
    system_prompt: 'You are a deterministic LangGraph v3 regression fixture.',
    model_id: await scriptedModelId(request),
    tool_ids: [],
    mcp_tool_ids: [],
    skill_ids: [],
    sub_agent_ids: [],
    middleware_configs: [],
  })
  if (!isRecord(agent)) throw new Error('agent create did not return an object')
  return { agentId: stringField(agent, 'id', 'agent'), csrfHeaders }
}

async function createConversation(
  request: APIRequestContext,
  setup: ScriptedAgentSetup,
  title: string,
): Promise<string> {
  const conversation = await apiPostJson(
    request,
    `${API_BASE}/api/agents/${setup.agentId}/conversations`,
    setup.csrfHeaders,
    { title },
  )
  if (!isRecord(conversation)) throw new Error('conversation create did not return an object')
  return stringField(conversation, 'id', 'conversation')
}

async function waitRunIdle(request: APIRequestContext, conversationId: string): Promise<void> {
  await expect
    .poll(
      async () => {
        const run = await apiGetJson(
          request,
          `${API_BASE}/api/conversations/${conversationId}/runs/active`,
        )
        return run === null ? null : 'active'
      },
      { timeout: 60_000, intervals: [500, 1000, 2000] },
    )
    .toBe(null)
}

function textField(record: Record<string, unknown>, key: string): string {
  const value = record[key]
  return typeof value === 'string' ? value : ''
}

function numberField(record: Record<string, unknown>, key: string): number | null {
  const value = record[key]
  return typeof value === 'number' ? value : null
}

function stringArrayField(record: Record<string, unknown>, key: string): readonly string[] {
  const value = record[key]
  return Array.isArray(value)
    ? value.filter((item): item is string => typeof item === 'string')
    : []
}

function messageRows(envelope: unknown): MessageRow[] {
  if (!isRecord(envelope)) throw new Error('messages response did not return an object')
  const rawMessages = envelope.messages
  if (!Array.isArray(rawMessages) || !rawMessages.every(isRecord)) {
    throw new Error('messages response did not include message records')
  }
  return rawMessages.map((message) => ({
    role: textField(message, 'role'),
    content: textField(message, 'content'),
    branchIndex: numberField(message, 'branch_index'),
    branchTotal: numberField(message, 'branch_total'),
    siblingCheckpointIds: stringArrayField(message, 'sibling_checkpoint_ids'),
  }))
}

async function loadMessages(
  request: APIRequestContext,
  conversationId: string,
): Promise<MessageRow[]> {
  const url = `${API_BASE}/api/conversations/${conversationId}/messages`
  let rows: MessageRow[] = []
  await expect
    .poll(
      async () => {
        const response = await request.get(url)
        if (response.status() === 409) {
          const body: unknown = await response.json()
          if (
            isRecord(body) &&
            isRecord(body.error) &&
            body.error.code === 'AG_UI_SNAPSHOT_REQUIRED'
          )
            return 'snapshot required'
        }
        rows = messageRows(await apiJson(response, `GET ${url}`))
        return 'ready'
      },
      { timeout: 15_000 },
    )
    .toBe('ready')
  return rows
}

async function waitForMessage(
  request: APIRequestContext,
  conversationId: string,
  role: string,
  contentNeedle: string,
): Promise<void> {
  await expect
    .poll(
      async () => countMessages(await loadMessages(request, conversationId), role, contentNeedle),
      { timeout: 60_000, intervals: [500, 1000, 2000] },
    )
    .toBe(1)
}

function branchAssistantMessage(messages: readonly MessageRow[]): MessageRow | null {
  return (
    messages.find(
      (message) =>
        message.role === 'assistant' &&
        message.branchTotal === 2 &&
        message.siblingCheckpointIds.length === 2,
    ) ?? null
  )
}

async function waitForAssistantBranch(
  request: APIRequestContext,
  conversationId: string,
  branchIndex: number,
): Promise<MessageRow> {
  let branchMessage: MessageRow | null = null
  await expect
    .poll(
      async () => {
        branchMessage = branchAssistantMessage(await loadMessages(request, conversationId))
        return branchMessage?.branchIndex ?? null
      },
      { timeout: 60_000, intervals: [500, 1000, 2000] },
    )
    .toBe(branchIndex)
  if (!branchMessage) throw new Error('assistant branch metadata was not available')
  return branchMessage
}

function countMessages(
  messages: readonly MessageRow[],
  role: string,
  contentNeedle: string,
): number {
  return messages.filter(
    (message) => message.role === role && message.content.includes(contentNeedle),
  ).length
}

async function expectPersistedRunSummary(page: Page, runId: string): Promise<void> {
  const summary = page.locator(
    `[data-testid="run-summary"][data-run-id="${runId}"]:not([data-testid="run-activity-strip"] *)`,
  )
  await expect(summary).toBeVisible({ timeout: 30_000 })
}

function tokenUsageButtons(page: Page) {
  return page.locator('main').getByRole('button', {
    name: /토큰 사용량 보기|Token Usage|Toggle Aria/,
  })
}

async function expectTokenUsageTotal(page: Page, total: string): Promise<void> {
  const button = tokenUsageButtons(page).last()
  await expect(button).toBeVisible({ timeout: 20_000 })
  await expect(button).toContainText(total)
}

function stringifyJson(value: unknown, label: string): string {
  const serialized = JSON.stringify(value)
  if (typeof serialized !== 'string') {
    throw new Error(`${label} could not be serialized`)
  }
  return serialized
}

function firstDebugTraceId(value: unknown): string {
  if (!isRecord(value)) throw new Error('debug traces response did not return an object')
  const traces = records(value.traces, 'debug traces')
  const firstTrace = traces[0]
  if (!firstTrace) throw new Error('debug traces response was empty')
  return stringField(firstTrace, 'trace_id', 'debug trace')
}

test.describe('LangGraph v3 regression coverage', () => {
  test.skip(process.env.PW_SKIP_BACKEND === '1', 'Requires the FastAPI backend')

  test('restores an interrupted HITL run after reload and redacts protocol traces/share data', async ({
    page,
    request,
    errors,
  }) => {
    test.setTimeout(180_000)
    const setup = await setupLangGraphV3Agent(request)

    try {
      await page.goto(`/agents/${setup.parentAgentId}/conversations/${setup.conversationId}`)
      const started = await waitForAgUiStart(
        page,
        () =>
          sendMessage(
            page,
            `E2E_LANGGRAPH_V3 ${SECRET_TOOL_ARGS_REQUEST} subagent=${setup.childRuntimeName}`,
          ),
        setup.conversationId,
      )

      const runId = await waitForActiveRun(request, setup.conversationId)
      expect(started.runId).toBe(runId)
      await waitForRunStatus(request, setup.conversationId, runId, 'interrupted')
      await errors.expectCompletedStream(started.request)
      await expect(page.getByText(/승인이 필요합니다|Approval Required/).last()).toBeVisible({
        timeout: 30_000,
      })
      await expect(page.locator('body')).not.toContainText(SECRET_TOOL_ARG_VALUE)

      await errors.expectReadyForReload(setup.conversationId)
      await page.reload()
      await expect(page.getByText(/승인이 필요합니다|Approval Required/).last()).toBeVisible({
        timeout: 30_000,
      })
      await expect(page.locator('body')).not.toContainText(SECRET_TOOL_ARG_VALUE)

      const continuation = page.waitForResponse((response) =>
        Boolean(readAgUiRunInput(response.request(), setup.conversationId)?.resume?.length),
      )
      await approveExecuteInSkill(page)
      const resumed = await continuation
      const resumedRunId = await acceptedPhysicalRun(request, resumed)
      await errors.expectCompletedStream(resumed.request())
      await waitForRunStatus(request, setup.conversationId, resumedRunId, 'completed')
      await waitForArtifact(request, setup.conversationId, REPORT_FILE)
      await expect(page.getByText(FINAL_TEXT).first()).toBeVisible({ timeout: 60_000 })
      await expectPersistedRunSummary(page, resumedRunId)
      await waitRunIdle(request, setup.conversationId)

      await errors.expectReadyForReload(setup.conversationId)
      await page.reload()
      await expect(page.getByText(FINAL_TEXT).first()).toBeVisible({ timeout: 60_000 })
      await expectPersistedRunSummary(page, resumedRunId)
      await expect(page.getByText(/승인이 필요합니다|Approval Required/)).toHaveCount(0)
      await expect(page.locator('body')).not.toContainText(SECRET_TOOL_ARG_VALUE)

      const traces = await apiGetJson(
        request,
        `${API_BASE}/api/conversations/${setup.conversationId}/traces`,
      )
      const tracesText = stringifyJson(traces, 'conversation traces')
      expect(tracesText).not.toContain(SECRET_TOOL_ARG_VALUE)
      expect(tracesText).toContain('<redacted>')

      const debugList = await apiGetJson(
        request,
        `${API_BASE}/api/conversations/${setup.conversationId}/debug/traces`,
      )
      const debugDetail = await apiGetJson(
        request,
        `${API_BASE}/api/conversations/${setup.conversationId}/debug/traces/${firstDebugTraceId(
          debugList,
        )}`,
      )
      const debugText = stringifyJson(debugDetail, 'debug trace detail')
      expect(debugText).not.toContain(SECRET_TOOL_ARG_VALUE)

      const share = await apiPostJson(
        request,
        `${API_BASE}/api/conversations/${setup.conversationId}/share`,
        setup.csrfHeaders,
      )
      if (!isRecord(share)) throw new Error('share create did not return an object')
      const sharedSnapshot = await apiGetJson(
        request,
        `${API_BASE}/api/shares/${stringField(share, 'share_token', 'share')}`,
      )
      const shareText = stringifyJson(sharedSnapshot, 'shared conversation')
      expect(shareText).not.toContain(SECRET_TOOL_ARG_VALUE)
      expect(shareText).toContain('<redacted>')

      expect(errors.console).toEqual([])
      expect(errors.network).toEqual([])
      await page.close()
    } finally {
      await apiDeleteOk(request, `${API_BASE}/api/agents/${setup.parentAgentId}`, setup.csrfHeaders)
      await apiDeleteOk(request, `${API_BASE}/api/agents/${setup.childAgentId}`, setup.csrfHeaders)
    }
  })

  test('keeps the delegated subagent result inline after reload and HITL resume', async ({
    page,
    request,
    errors,
  }) => {
    test.setTimeout(180_000)
    const setup = await setupLangGraphV3Agent(request)
    const subagentChip = page.getByText(setup.childName).first()
    const subagentResult = page.getByText('E2E subagent scoped result ready.').first()
    try {
      await page.goto(`/agents/${setup.parentAgentId}/conversations/${setup.conversationId}`)
      const started = await waitForAgUiStart(
        page,
        () => sendMessage(page, `E2E_LANGGRAPH_V3 subagent=${setup.childRuntimeName}`),
        setup.conversationId,
      )

      const runId = await waitForActiveRun(request, setup.conversationId)
      expect(started.runId).toBe(runId)
      await waitForRunStatus(request, setup.conversationId, runId, 'interrupted')
      await errors.expectCompletedStream(started.request)
      await expectDelegatedPlan(page)
      await expect(subagentChip).toBeVisible()
      await expect(subagentResult).toBeVisible()

      await waitForThreadStateText(
        request,
        setup.conversationId,
        'Render delegated subagent progress',
      )
      await expect(page.getByText(/승인이 필요합니다|Approval Required/).last()).toBeVisible()
      await errors.expectReadyForReload(setup.conversationId)
      await page.reload()
      await expect(page.getByText(/승인이 필요합니다|Approval Required/).last()).toBeVisible({
        timeout: 30_000,
      })
      const continuation = page.waitForResponse((response) =>
        Boolean(readAgUiRunInput(response.request(), setup.conversationId)?.resume?.length),
      )
      await approveExecuteInSkill(page)
      const resumed = await continuation
      const resumedRunId = await acceptedPhysicalRun(request, resumed)
      await errors.expectCompletedStream(resumed.request())
      await waitForRunStatus(request, setup.conversationId, resumedRunId, 'completed')
      await waitForArtifact(request, setup.conversationId, REPORT_FILE)
      await expect(page.getByText(FINAL_TEXT).first()).toBeVisible({ timeout: 60_000 })

      await expect(subagentChip).toBeVisible()
      await expect(subagentResult).toBeVisible({ timeout: 30_000 })

      await expectPersistedRunSummary(page, resumedRunId)
      await errors.expectReadyForReload(setup.conversationId)
      await page.reload()
      await expect(page.getByText(FINAL_TEXT).first()).toBeVisible({ timeout: 60_000 })
      await expect(subagentChip).toBeVisible()
      await expect(subagentResult).toBeVisible({ timeout: 30_000 })

      expect(errors.console).toEqual([])
      expect(errors.network).toEqual([])
      await page.close()
    } finally {
      await apiDeleteOk(request, `${API_BASE}/api/agents/${setup.parentAgentId}`, setup.csrfHeaders)
      await apiDeleteOk(request, `${API_BASE}/api/agents/${setup.childAgentId}`, setup.csrfHeaders)
    }
  })

  test('keeps the selected regenerated branch after reload', async ({ page, request, errors }) => {
    test.setTimeout(120_000)
    const setup = await createScriptedAgent(request, `E2E v3 Branch ${Date.now()}`)

    try {
      const conversationId = await createConversation(request, setup, 'v3 branch persistence')
      await page.goto(`/agents/${setup.agentId}/conversations/${conversationId}`)
      const firstRunId = await sendMessageForRun(
        page,
        conversationId,
        'E2E branch persistence first turn',
      )
      await waitForRunStatus(request, conversationId, firstRunId, 'completed')
      await waitForMessage(
        request,
        conversationId,
        'assistant',
        'E2E scripted document model is ready.',
      )
      await expectPlainScriptedReply(page, request, conversationId, firstRunId)
      await errors.expectReadyForReload(conversationId)
      await page.reload()
      await expectPlainScriptedReply(page, request, conversationId, firstRunId)

      const regeneratedRunId = await waitForAcceptedRunStart(page, conversationId, async () => {
        await page.getByRole('button', { name: '재생성' }).first().click()
      })
      await waitForRunStatus(request, conversationId, regeneratedRunId, 'completed')
      const regenerated = await waitForAssistantBranch(request, conversationId, 1)
      await expectPlainScriptedReply(page, request, conversationId, regeneratedRunId)

      const previousCheckpointId = regenerated.siblingCheckpointIds[0]
      if (!previousCheckpointId) throw new Error('previous branch checkpoint id was missing')
      const reply = page.locator('[data-moldy-message-role="assistant"]').last()
      await expect(reply.getByText('2/2', { exact: true })).toBeVisible()
      const [switched] = await Promise.all([
        page.waitForResponse(
          (response) =>
            response.request().method() === 'POST' &&
            new URL(response.url()).pathname ===
              `/api/conversations/${conversationId}/messages/switch-branch`,
        ),
        reply.getByRole('button', { name: '이전 분기', exact: true }).click(),
      ])
      expect(switched.ok()).toBe(true)
      expect(switched.request().postDataJSON()).toEqual({ checkpoint_id: previousCheckpointId })
      await waitForAssistantBranch(request, conversationId, 0)
      await expectPlainScriptedReply(page, request, conversationId, firstRunId)

      await errors.expectReadyForReload(conversationId)
      await page.reload()
      await expect(page.getByText('1/2').first()).toBeVisible({ timeout: 30_000 })
      await expectPlainScriptedReply(page, request, conversationId, firstRunId)
      await expect(page.getByText('E2E scripted document model is ready.').first()).toBeVisible()

      expect(errors.console).toEqual([])
      expect(errors.network).toEqual([])
      await page.close()
    } finally {
      await apiDeleteOk(request, `${API_BASE}/api/agents/${setup.agentId}`, setup.csrfHeaders)
    }
  })

  test('does not duplicate messages when a slow stream reconnects after reload', async ({
    page,
    request,
    errors,
  }) => {
    test.setTimeout(120_000)
    const setup = await createScriptedAgent(request, `E2E v3 Reconnect ${Date.now()}`)

    try {
      const conversationId = await createConversation(request, setup, 'v3 reconnect dedupe')
      const prompt = 'E2E_SLOW_STREAM reconnect dedupe'

      await page.goto(`/agents/${setup.agentId}/conversations/${conversationId}`)
      const acceptedId = await sendMessageForRun(page, conversationId, prompt)
      await expect(page.locator(`[data-moldy-run-spinner="${conversationId}"]`)).toBeVisible({
        timeout: 10_000,
      })
      expect(await waitForActiveRun(request, conversationId)).toBe(acceptedId)

      await page.reload()
      const restoredSpinner = page.locator(`[data-moldy-run-spinner="${conversationId}"]`)
      const restoredFinalMessage = page.getByText(SLOW_STREAM_RESPONSE).first()
      await expect
        .poll(
          async () =>
            (await restoredSpinner.isVisible().catch(() => false)) ||
            (await restoredFinalMessage.isVisible().catch(() => false)),
          { timeout: 15_000 },
        )
        .toBe(true)
      await expect(restoredFinalMessage).toBeVisible({ timeout: 45_000 })
      await waitRunIdle(request, conversationId)

      const messages = await loadMessages(request, conversationId)
      expect(countMessages(messages, 'user', prompt)).toBe(1)
      expect(countMessages(messages, 'assistant', SLOW_STREAM_RESPONSE)).toBe(1)

      expect(errors.console).toEqual([])
      expect(errors.network).toEqual([])
    } finally {
      await apiDeleteOk(request, `${API_BASE}/api/agents/${setup.agentId}`, setup.csrfHeaders)
    }
  })

  test('resets token usage state when switching between conversations', async ({
    page,
    request,
    errors,
  }) => {
    test.setTimeout(120_000)
    const setup = await createScriptedAgent(request, `E2E v3 Usage ${Date.now()}`)

    try {
      const conversationA = await createConversation(request, setup, 'v3 usage A')
      const conversationB = await createConversation(request, setup, 'v3 usage B')

      await page.goto(`/agents/${setup.agentId}/conversations/${conversationA}`)
      const startA=await waitForAgUiStart(page,()=>sendMessage(page,`${TOKEN_USAGE_MARKER} A`),conversationA)
      await errors.expectCompletedStream(startA.request)
      await waitForMessage(request, conversationA, 'assistant', TOKEN_USAGE_RESPONSE)
      await waitRunIdle(request, conversationA)
      await errors.expectReadyForReload(conversationA)
      await page.reload()
      await expect(page.getByText(TOKEN_USAGE_RESPONSE).first()).toBeVisible({ timeout: 45_000 })
      await expectTokenUsageTotal(page, '42')
      await waitRunIdle(request, conversationA)

      await page
        .locator(
          `[data-chat-session-href="/agents/${setup.agentId}/conversations/${conversationB}"] a`,
        )
        .click()
      await expect(page).toHaveURL(
        new RegExp(`/agents/${setup.agentId}/conversations/${conversationB}$`),
      )
      await expect(tokenUsageButtons(page)).toHaveCount(0)

      const startB=await waitForAgUiStart(page,()=>sendMessage(page,`${TOKEN_USAGE_MARKER} B`),conversationB)
      await errors.expectCompletedStream(startB.request)
      await waitForMessage(request, conversationB, 'assistant', TOKEN_USAGE_RESPONSE)
      await waitRunIdle(request, conversationB)
      await errors.expectReadyForReload(conversationB)
      await page.reload()
      await expect(page.getByText(TOKEN_USAGE_RESPONSE).first()).toBeVisible({ timeout: 45_000 })
      await expect(tokenUsageButtons(page)).toHaveCount(1)
      await expectTokenUsageTotal(page, '42')
      await waitRunIdle(request, conversationB)

      expect(errors.console).toEqual([])
      expect(errors.network).toEqual([])
    } finally {
      await apiDeleteOk(request, `${API_BASE}/api/agents/${setup.agentId}`, setup.csrfHeaders)
    }
  })
})
