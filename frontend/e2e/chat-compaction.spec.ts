import type { APIRequestContext, Page, TestInfo } from '@playwright/test'
import { purgeAgentAndModel } from './helpers/agent-purge'
import {
  API_BASE,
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
  sendMessage,
  sendMessageForRun,
  stringField,
  waitForRunStatus,
} from './langgraph-v3-helpers'

// Auto-compaction marker E2E (dev-plan-context-compaction-marker.md).
//
// deepagents' SummarizationMiddleware compacts the message history once the
// token count crosses 85% of ``model.profile["max_input_tokens"]`` — which Moldy
// sources from ``models.context_window`` (Phase 0). To make compaction fire
// deterministically in CI we register a *dedicated* keyless scripted model with a
// small context window and bind a throwaway agent to it. Deep Agents 0.7.30+ counts
// the system prompt and tool schemas against the input budget and fails a request
// that still does not fit after compaction, so the window must hold that overhead:
// each padded turn is about 45% of the window (approximate count, 4 chars per
// token), so the second warm-up crosses the 85% trigger and every later turn
// compacts again while the compacted request still fits. The model is unique per run (no mutation of the
// shared seeded scripted model), so this stays isolated even under parallel
// workers.
const SCRIPTED_PROVIDER = 'e2e_scripted'
const COMPACTION_CONTEXT_WINDOW = 24_000
// ``E2E_SLOW_STREAM`` makes the scripted model stream its answer in ~0.75s chunks
// (≈4.5s total), keeping the run activity strip mounted long enough to observe the
// transient compaction pill before the run finishes.
const SLOW_STREAM_MARKER = 'E2E_SLOW_STREAM'
const CONTEXT_PADDING = '이것은 컨텍스트를 채우기 위한 아주 긴 질문입니다 '.repeat(1_600)
// Same i18n strings the components render (frontend/messages/ko.json):
//  - chat.activity.compaction  → run activity strip pill (running + complete)
//  - chat.compaction.summary   → permanent marker on the compacted turn
const COMPACTION_RUNNING_TEXT = '이전 대화를 압축하는 중'
const COMPACTION_SUMMARY_TEXT = '이전 대화를 요약해 컨텍스트를 정리했어요'
// The scripted model's generic reply (app/agent_runtime/e2e_scripted_model.py).
const SCRIPTED_GENERIC_REPLY = 'E2E scripted document model is ready.'
const SCRIPTED_SLOW_REPLY = 'E2E slow stream completed after detached navigation.'
const RUNTIME_POLICY_CAPTURE_VIEWPORTS = [375, 768, 1280] as const

type SummarizationPolicy =
  | { readonly mode: 'auto' }
  | { readonly mode: 'preset'; readonly preset: 'balanced_context_v1' }

interface CompactionSetup {
  readonly agentId: string
  readonly conversationId: string
  readonly modelId: string
  readonly csrfHeaders: CsrfHeaders
}

async function captureBoundedCompactionState(
  page: Page,
  testInfo: TestInfo,
  summarization: SummarizationPolicy,
): Promise<void> {
  if (testInfo.project.name !== 'scripted-capture') return

  const policyName = summarization.mode === 'auto' ? 'auto' : summarization.preset
  for (const width of RUNTIME_POLICY_CAPTURE_VIEWPORTS) {
    await page.setViewportSize({ width, height: 960 })
    const summary = page.getByTestId('compaction-summary').first()
    await summary.scrollIntoViewIfNeeded()
    await expect(summary).toBeInViewport()
    await page.screenshot({
      path: testInfo.outputPath(`compaction-bounded-${policyName}-${width}.png`),
      fullPage: false,
    })
  }
}

function runtimePolicy(summarization: SummarizationPolicy) {
  return {
    version: 1,
    filesystem: { mode: 'artifact_write' as const },
    todo: { enabled: true },
    summarization,
  }
}

async function createSmallContextScriptedModel(
  request: APIRequestContext,
  csrfHeaders: CsrfHeaders,
): Promise<string> {
  const unique = Date.now()
  const model = await apiPostJson(request, `${API_BASE}/api/models`, csrfHeaders, {
    provider: SCRIPTED_PROVIDER,
    model_name: `compaction-scripted-${unique}`,
    display_name: `E2E Compaction Scripted ${unique}`,
    context_window: COMPACTION_CONTEXT_WINDOW,
    cost_per_input_token: 0,
    cost_per_output_token: 0,
    supports_function_calling: true,
    input_modalities: ['text'],
    output_modalities: ['text'],
    source: 'manual',
    is_visible: true,
  })
  if (!isRecord(model)) throw new Error('compaction model create did not return an object')
  return stringField(model, 'id', 'compaction model')
}

async function setupCompactionAgent(
  request: APIRequestContext,
  summarization: SummarizationPolicy,
): Promise<CompactionSetup> {
  const csrfHeaders = await loginApi(request)
  const modelId = await createSmallContextScriptedModel(request, csrfHeaders)
  const unique = Date.now()
  const agent = await apiPostJson(request, `${API_BASE}/api/agents`, csrfHeaders, {
    name: `E2E Compaction Agent ${unique}`,
    description: 'Auto-compaction marker E2E fixture (tiny context window).',
    system_prompt: 'You are a helpful assistant. Answer concisely.',
    model_id: modelId,
    tool_ids: [],
    mcp_tool_ids: [],
    skill_ids: [],
    sub_agent_ids: [],
    middleware_configs: [],
    runtime_policy: runtimePolicy(summarization),
  })
  if (!isRecord(agent)) throw new Error('compaction agent create did not return an object')
  const agentId = stringField(agent, 'id', 'compaction agent')
  expect(agent.runtime_policy_source).toBe('stored')
  expect(agent.runtime_policy).toEqual(runtimePolicy(summarization))
  const conversation = await apiPostJson(
    request,
    `${API_BASE}/api/agents/${agentId}/conversations`,
    csrfHeaders,
    { title: 'Auto-compaction marker E2E' },
  )
  if (!isRecord(conversation)) throw new Error('conversation create did not return an object')
  return {
    agentId,
    conversationId: stringField(conversation, 'id', 'conversation'),
    modelId,
    csrfHeaders,
  }
}

async function enableHistoryArchive(
  request: APIRequestContext,
  csrf: CsrfHeaders,
): Promise<() => Promise<void>> {
  const orgs = await apiGetJson(request, `${API_BASE}/api/me/organizations`)
  const active = Array.isArray(orgs) && orgs.filter(isRecord).find((org) => org.is_active === true)
  if (!active) throw new Error('No active organization for compaction')
  const url = `${API_BASE}/api/orgs/${stringField(active, 'id', 'active organization')}/retention`
  const current = await apiGetJson(request, url)
  if (
    !isRecord(current) ||
    typeof current.archive_days !== 'number' ||
    !current.archive_writes_available
  ) {
    throw new Error('The archive viewer needs an available archive writer')
  }
  const write = async (view: Record<string, unknown>, days: number) => {
    const response = await request.put(url, {
      headers: { ...csrf, 'If-Match': `"${stringField(view, 'updated_at', 'org retention')}"` },
      data: {
        conversation_days: view.conversation_days,
        agent_trash_days: view.agent_trash_days,
        removed_member_days: view.removed_member_days,
        experience_memory_days: view.experience_memory_days,
        archive_days: days,
      },
    })
    const result = await apiJson(response, 'save archive period')
    expect(result).toMatchObject({ saved: true, policy: { archive_days: days } })
  }
  if (current.archive_days > 0) return async () => {}
  await write(current, 1)
  return async () => {
    const fresh = await apiGetJson(request, url)
    if (!isRecord(fresh)) throw new Error('Missing organization retention on cleanup')
    if (fresh.archive_days === 1) await write(fresh, 0)
  }
}

// Warm-up turns use the scripted model's instant generic reply, which finishes
// faster than ``/runs/active`` can be polled — so completion is observed via the
// UI (the Nth identical reply has rendered) rather than the run-status API.
async function sendAndAwaitReply(
  page: Page,
  text: string,
  expectedReplyCount: number,
): Promise<void> {
  await sendMessage(page, text)
  await expect
    .poll(() => page.getByText(SCRIPTED_GENERIC_REPLY).count(), {
      timeout: 60_000,
      intervals: [250, 500, 1000],
    })
    .toBeGreaterThanOrEqual(expectedReplyCount)
}

async function expectStoredRunPolicy(
  request: APIRequestContext,
  conversationId: string,
  runId: string,
): Promise<void> {
  const run = await apiGetJson(
    request,
    `${API_BASE}/api/conversations/${conversationId}/runs/${runId}`,
  )
  if (!isRecord(run)) throw new Error('compaction run did not return an object')
  expect(run.runtime_policy_source).toBe('stored')
  expect(run.runtime_policy_version).toBe(1)
  expect(run.runtime_policy_hash).toMatch(/^[a-f0-9]{64}$/)
}

test.describe('Auto-compaction marker', () => {
  test.skip(process.env.PW_SKIP_BACKEND === '1', 'Requires the FastAPI backend')
  test.skip(
    process.env.NEXT_PUBLIC_CHAT_RUNTIME === 'legacy',
    'Skipped for the legacy chat runtime',
  )

  async function runStoredCompactionScenario(
    page: Page,
    request: APIRequestContext,
    testInfo: TestInfo,
    errors: {
      readonly console: readonly string[]
      readonly network: readonly string[]
      readonly page: readonly string[]
    },
    summarization: SummarizationPolicy,
  ): Promise<void> {
    const setup = await setupCompactionAgent(request, summarization)

    try {
      await page.goto(`/agents/${setup.agentId}/conversations/${setup.conversationId}`)

      // Warm up the thread so the history crosses the compaction trigger.
      await sendAndAwaitReply(page, `${CONTEXT_PADDING} [warmup 1]`, 1)
      await sendAndAwaitReply(page, `${CONTEXT_PADDING} [warmup 2]`, 2)

      // Capture the first compaction while the slow stream keeps the transient
      // activity strip visible. ``run.start`` supplies the accepted id even when
      // the backend completes a fast run before active-run polling begins.
      const firstRunId = await sendMessageForRun(
        page,
        setup.conversationId,
        `${SLOW_STREAM_MARKER} ${CONTEXT_PADDING} [capture 1]`,
      )

      const compactionPill = page
        .getByTestId('run-activity-strip')
        .locator('[data-kind="compaction"]')
      await expect(compactionPill).toBeVisible({ timeout: 30_000 })
      await expect(compactionPill).toContainText(COMPACTION_RUNNING_TEXT)

      await waitForRunStatus(request, setup.conversationId, firstRunId, 'completed')
      await expectStoredRunPolicy(request, setup.conversationId, firstRunId)
      await expect(page.getByText(SCRIPTED_SLOW_REPLY, { exact: true })).toBeVisible({
        timeout: 30_000,
      })

      // A subsequent long turn must compact again and retain both Korean markers.
      const secondRunId = await sendMessageForRun(
        page,
        setup.conversationId,
        `${CONTEXT_PADDING} [capture 2]`,
      )
      await waitForRunStatus(request, setup.conversationId, secondRunId, 'completed')
      await expectStoredRunPolicy(request, setup.conversationId, secondRunId)
      await expect
        .poll(() => page.getByTestId('compaction-summary').count(), {
          timeout: 30_000,
          intervals: [250, 500, 1000],
        })
        .toBeGreaterThanOrEqual(2)
      await expect(page.getByTestId('compaction-summary').first()).toContainText(
        COMPACTION_SUMMARY_TEXT,
      )
      await expect(page.getByText(SCRIPTED_GENERIC_REPLY, { exact: true })).toHaveCount(3)
      await captureBoundedCompactionState(page, testInfo, summarization)

      // A normal interaction after compaction must still finish safely rather
      // than leaving the conversation at a summary/checkpoint boundary.
      const followUpRunId = await sendMessageForRun(
        page,
        setup.conversationId,
        'E2E post-compaction follow-up',
      )
      await waitForRunStatus(request, setup.conversationId, followUpRunId, 'completed')
      await expectStoredRunPolicy(request, setup.conversationId, followUpRunId)
      await expect(page.getByText(SCRIPTED_GENERIC_REPLY, { exact: true })).toHaveCount(4)

      expect(await page.locator('body').textContent()).not.toContain('moldy.compaction')
      expect(await page.locator('body').textContent()).not.toContain('offload_path')
      expect(errors.console).toEqual([])
      expect(errors.network).toEqual([])
      expect(errors.page).toEqual([])
    } finally {
      // The fixture is dedicated to this test: deleting only archives the agent (B-08),
      // which keeps holding the model, so purge it before deleting the model. The
      // isolated lane's throwaway database is the final cleanup boundary.
      await purgeAgentAndModel(request, setup.csrfHeaders, setup.agentId, setup.modelId)
    }
  }

  test('compact history viewer opens verified earlier messages without starting a new run', async ({
    page,
    request,
  }) => {
    test.setTimeout(210_000)
    const setup = await setupCompactionAgent(request, { mode: 'auto' })
    const approvedText = '기록 보관 검수용 문서의 제목은 겨울 정원입니다.'
    let restore: (() => Promise<void>) | undefined
    try {
      restore = await enableHistoryArchive(request, setup.csrfHeaders)
      await page.goto(`/agents/${setup.agentId}/conversations/${setup.conversationId}`)
      await sendAndAwaitReply(page, `${approvedText} ${CONTEXT_PADDING}`, 1)
      await sendAndAwaitReply(page, `두 번째 질문 ${CONTEXT_PADDING}`, 2)
      const runId = await sendMessageForRun(
        page,
        setup.conversationId,
        `${SLOW_STREAM_MARKER} ${CONTEXT_PADDING}`,
      )
      await waitForRunStatus(request, setup.conversationId, runId, 'completed')

      const marker = page.getByTestId('compaction-summary').last()
      await expect(marker.getByRole('button', { name: '요약 전 대화 보기' })).toBeVisible()
      const mutations: string[] = []
      const apiPrefix = `/api/conversations/${setup.conversationId}/`
      page.on('request', (entry) => {
        const path = new URL(entry.url()).pathname
        if (
          path.startsWith(apiPrefix) &&
          entry.method() !== 'GET' &&
          entry.method() !== 'OPTIONS'
        ) {
          mutations.push(`${entry.method()} ${path}`)
        }
      })
      const waitForEvidence = () =>
        page.waitForResponse(
          (res) =>
            res.request().method() === 'GET' &&
            new URL(res.url()).pathname.startsWith(`${apiPrefix}history-evidence/`),
        )
      const responsePromise = waitForEvidence()
      await marker.getByRole('button', { name: '요약 전 대화 보기' }).click()
      const response = await responsePromise
      expect(response.status()).toBe(200)
      expect(response.headers()['cache-control']).toContain('no-store')
      const evidence: unknown = await response.json()
      if (!isRecord(evidence)) throw new Error('Missing compaction evidence')
      expect(evidence.checkpoint_id).toBe(new URL(response.url()).pathname.split('/').at(-1))
      expect(evidence.history_id).toMatch(/^history_[a-f0-9]{24}$/)
      expect(evidence.content_sha256).toMatch(/^[a-f0-9]{64}$/)
      expect(evidence.cutoff_index).toBeGreaterThan(0)
      expect(evidence.format).toBe('jsonl')
      expect(JSON.stringify(evidence)).not.toMatch(
        /offload_path|\/\.moldy-offload\/|\.moldy-internal/,
      )
      await expect(marker.locator('dd').filter({ hasText: approvedText })).toBeVisible()
      const pinned = new URL(response.url())
      pinned.searchParams.set(
        'expected_sha256',
        stringField(evidence, 'content_sha256', 'history evidence'),
      )
      const reread = await apiGetJson(request, pinned.toString())
      expect(reread).toEqual(evidence)
      await marker.getByRole('button', { name: '접기' }).click()
      await expect(marker.locator('dd')).toHaveCount(0)
      expect(mutations).toEqual([])

      await page.reload()
      const restored = page.getByTestId('compaction-summary').last()
      const reloadResponse = waitForEvidence()
      await restored.getByRole('button', { name: '요약 전 대화 보기' }).click()
      expect(await (await reloadResponse).json()).toEqual(evidence)
      await expect(restored.locator('dd').filter({ hasText: approvedText })).toBeVisible()
      const ownerMessage = restored.locator('xpath=ancestor::*[@data-moldy-message-id][1]')
      const messageId = await ownerMessage.getAttribute('data-moldy-message-id')
      if (!messageId) throw new Error('Compaction marker missing its message anchor')
      await restored.getByRole('button', { name: '접기' }).click()
      const followUpRunId = await sendMessageForRun(
        page,
        setup.conversationId,
        '짧은 후속 질문입니다.',
      )
      await waitForRunStatus(request, setup.conversationId, followUpRunId, 'completed')
      const earlier = page
        .locator(`[data-moldy-message-id=${JSON.stringify(messageId)}]`)
        .getByTestId('compaction-summary')
      const earlierResponse = waitForEvidence()
      await earlier.getByRole('button', { name: '요약 전 대화 보기' }).click()
      const earlierEvidence: unknown = await (await earlierResponse).json()
      if (!isRecord(earlierEvidence)) throw new Error('Missing earlier compaction evidence')
      expect(earlierEvidence.history_id).toBe(evidence.history_id)
      expect(earlierEvidence.checkpoint_id).toBe(evidence.checkpoint_id)
      expect(earlierEvidence.cutoff_index).toBe(evidence.cutoff_index)
      expect(earlierEvidence.content_sha256).toBe(evidence.content_sha256)
      await expect(earlier.locator('dd').filter({ hasText: approvedText })).toBeVisible()
    } finally {
      try {
        await restore?.()
      } finally {
        await purgeAgentAndModel(request, setup.csrfHeaders, setup.agentId, setup.modelId)
      }
    }
  })

  test('stored auto policy shows bounded compaction projection for two compactions', async ({
    page,
    request,
    errors,
  }, testInfo) => {
    test.setTimeout(210_000)
    await runStoredCompactionScenario(page, request, testInfo, errors, { mode: 'auto' })
  })

  test('stored balanced preset shows bounded compaction projection for two compactions', async ({
    page,
    request,
    errors,
  }, testInfo) => {
    test.setTimeout(210_000)
    await runStoredCompactionScenario(page, request, testInfo, errors, {
      mode: 'preset',
      preset: 'balanced_context_v1',
    })
  })
})
