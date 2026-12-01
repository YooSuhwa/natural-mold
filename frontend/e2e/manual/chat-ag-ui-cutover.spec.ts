import { createHash, randomUUID } from 'node:crypto'
import { readFile } from 'node:fs/promises'
import type { APIRequestContext, Page } from '@playwright/test'
import { z } from 'zod'

import { API_BASE, apiDeleteOk, apiGetJson, apiJson, apiPostJson, expect, test } from '../fixtures'
import { inputHasExactHuman, queueState } from '../chat-message-queue-actions'
import { parseConversationRunStartUrl } from '../../scripts/e2e-run-start-response'
import { commandMethod, waitForAcceptedRunStart as waitForV3Start } from '../helpers/run-start'
import {
  company,
  databaseState,
  observeMutations,
  observeStandardStreams,
  openReplica,
  requiredEnvironment,
  savedMessages,
  snapshotResponse,
  standardCommand,
} from '../helpers/ag-ui-cutover'
import {
  FINAL_TEXT,
  NOTES_FILE,
  REPORT_FILE,
  expectFinalTextVisible,
  sendMessage,
  setupLangGraphV3Agent,
  waitForArtifact,
  waitForRunStatus,
} from '../langgraph-v3-helpers'

const readyAnswer = 'E2E scripted document model is ready.'
const finalAnswer =
  'E2E LangGraph v3 validation complete: todos, subagent, artifact, usage, and replay are ready.'
const approval = (page: Page) =>
  page.getByTestId('approval-approve-button').filter({ visible: true })
const polling = { timeout: 60_000, intervals: [300, 500, 1000] }

async function versions(request: APIRequestContext, conversationId: string) {
  const result = z
    .array(z.object({ id: z.string(), display_name: z.string() }))
    .parse(await apiGetJson(request, `${API_BASE}/api/conversations/${conversationId}/artifacts`))
  return Promise.all(
    [REPORT_FILE, NOTES_FILE].map(async (displayName) => {
      const items = result.filter((item) => item.display_name === displayName)
      expect(items).toHaveLength(1)
      const response = await request.get(`${API_BASE}/api/artifacts/${items[0].id}/download`)
      expect(response.status()).toBe(200)
      const bytes = await response.body()
      expect(bytes.length).toBeGreaterThan(0)
      return {
        id: items[0].id,
        displayName,
        sha256: createHash('sha256').update(bytes).digest('hex'),
      }
    }),
  )
}

// Dedicated two-replica cutover stack. The primary Next build uses AG-UI, the rollback build
// uses langgraph_v3, and their browser origins share the session cookie's loopback hostname.
test('reads one delegated chat across replicas, approval, AG-UI cutover and rollback', async ({
  browser,
  context,
  page,
  request,
}, testInfo) => {
  test.setTimeout(300_000)
  const primaryUrl = testInfo.project.use.baseURL
  if (!primaryUrl) throw new Error('The AG-UI gate needs a frontend baseURL')
  const rollbackUrl = requiredEnvironment('E2E_AGUI_LEGACY_FRONTEND_URL')
  expect(new URL(rollbackUrl).origin).not.toBe(new URL(primaryUrl).origin)
  const setup = await setupLangGraphV3Agent(request)
  const { conversationId, parentAgentId } = setup
  const path = `/agents/${parentAgentId}/conversations/${conversationId}`
  const standardUrl = new URL(path, primaryUrl).href
  const previousUrl = new URL(path, rollbackUrl).href
  const base = `${API_BASE}/api/conversations/${conversationId}`
  const replica = await openReplica(browser, context)
  const outsider = await openReplica(browser, null)
  const reader = await replica.newPage()
  const observer = await outsider.newPage()
  await Promise.all([
    observeStandardStreams(page, conversationId),
    observeStandardStreams(reader, conversationId),
  ])
  const writes = observeMutations(page, conversationId)
  const readerWrites = observeMutations(reader, conversationId)
  const oldQuestion = `기존 대화 ${randomUUID()}`
  try {
    // Persist a conversation through the actual old UI before enabling the standard reader.
    await page.goto(previousUrl)
    const historicalRun = await waitForV3Start(page, conversationId, () =>
      sendMessage(page, oldQuestion),
    )
    await waitForRunStatus(request, conversationId, historicalRun, 'completed')
    await expect(page.getByText(readyAnswer, { exact: true }).first()).toBeVisible()
    const [original] = (await savedMessages(request, conversationId)).filter(
      (m) => m.role === 'user' && m.content === oldQuestion,
    )
    expect(original?.branch_checkpoint_id).toEqual(expect.any(String))
    expect(writes).toEqual(['run.start'])
    const beforeCutover = databaseState(conversationId)

    await Promise.all([snapshotResponse(page, conversationId, 'a'), page.goto(standardUrl)])
    await expect(page.getByText(oldQuestion, { exact: true })).toBeVisible()
    expect(databaseState(conversationId)).toEqual(beforeCutover)
    const question = `새 채팅 통신 ${randomUUID()}`
    const ordinary = await standardCommand(
      page,
      conversationId,
      () => sendMessage(page, question),
      'success',
      readyAnswer,
    )
    await expect(page.getByText(question, { exact: true })).toBeVisible()
    expect(ordinary.body.resume ?? []).toHaveLength(0)
    const baseline = databaseState(conversationId)
    expect(baseline.counts.runs).toBe(beforeCutover.counts.runs + 1)

    // Restore through the other replica while the slow delegated child is still running.
    const delegated = standardCommand(
      page,
      conversationId,
      () =>
        sendMessage(page, `E2E_LANGGRAPH_V3 subagent=${setup.childRuntimeName} slow_subagent=true`),
      'interrupt',
    )
    // Await both operations so a failed send can never leave an unhandled rejected promise.
    const [interrupted, attached] = await Promise.all([
      delegated,
      (async () => {
        await expect
          .poll(
            () =>
              databaseState(conversationId).runs.filter((run) => run.status === 'running').length,
            polling,
          )
          .toBe(1)
        const [attach] = await Promise.all([
          reader.waitForResponse((response) => {
            const path = new URL(response.url()).pathname
            return (
              response.request().method() === 'GET' &&
              path.startsWith(`/api/conversations/${conversationId}/ag-ui/`) &&
              path.endsWith('/stream')
            )
          }),
          snapshotResponse(reader, conversationId, 'b'),
          reader.goto(standardUrl),
        ])
        expect(attach.status()).toBe(200)
        expect(await attach.headerValue('x-moldy-e2e-worker')).toBe('b')
        await expect(reader.getByText(/E2E subagent visual matrix:/).first()).toBeVisible({
          timeout: 45_000,
        })
        await expect(approval(reader)).toBeVisible({ timeout: 75_000 })
        return new URL(attach.url())
      })(),
    ])
    const attachRunId = attached.searchParams.get('runId') ?? attached.pathname.split('/').at(-2)
    expect(decodeURIComponent(attachRunId ?? '')).toBe(interrupted.body.runId)
    expect(interrupted.verified.interruptIds).toHaveLength(1)
    await expect(approval(page)).toBeVisible()
    await expect
      .poll(
        () =>
          databaseState(conversationId).runs.filter((run) => run.status === 'interrupted').length,
        polling,
      )
      .toBe(1)
    const pending = databaseState(conversationId)
    expect(pending.counts.runs).toBe(baseline.counts.runs + 1)
    expect(pending.skillExecutions).toBe(baseline.skillExecutions)
    expect(readerWrites).toEqual([])

    // Roll back the initiating tab during a pending approval. This is a transport read on each UI.
    await page.goto(previousUrl)
    await expect(approval(page)).toBeVisible()
    await expect(page.getByText('docx-document').last()).toBeVisible()
    expect(databaseState(conversationId)).toEqual(pending)
    expect(writes).toEqual(['run.start', 'ag-ui', 'ag-ui'])

    // A real second-company login must not learn whether this chat or its child output exists.
    const login = await outsider.request.post(`${API_BASE}/api/auth/login`, {
      data: {
        email: requiredEnvironment('MOLDY_AGUI_OTHER_EMAIL'),
        password: requiredEnvironment('MOLDY_AGUI_OTHER_PASSWORD'),
      },
    })
    expect(login.ok()).toBeTruthy()
    const [mine, foreign] = await Promise.all([company(request), company(outsider.request)])
    expect(foreign.id).not.toBe(mine.id)
    expect(foreign.tenant_id).not.toBe(mine.tenant_id)
    const denied = await outsider.request.get(`${base}/ag-ui/snapshot`)
    const missing = await outsider.request.get(
      `${API_BASE}/api/conversations/${randomUUID()}/ag-ui/snapshot`,
    )
    expect([denied.status(), missing.status()]).toEqual([404, 404])
    expect(await denied.text()).not.toContain(oldQuestion)
    const hiddenStream = await outsider.request.get(
      `${base}/ag-ui/runs/${encodeURIComponent(interrupted.body.runId)}/stream`,
    )
    expect(hiddenStream.status()).toBe(404)
    await Promise.all([
      observer.waitForResponse(
        (response) => {
          const url = new URL(response.url())
          return (
            response.request().method() === 'GET' &&
            url.pathname === `/api/conversations/${conversationId}/ag-ui/history-page` &&
            response.status() === 404
          )
        },
      ),
      observer.goto(standardUrl),
    ])
    await expect(
      observer
        .getByRole('alert')
        .filter({ hasText: /이 대화를 열 수 없어요|this chat is unavailable/i }),
    ).toBeVisible()
    await expect(observer.getByText(oldQuestion, { exact: true })).toHaveCount(0)
    expect(databaseState(conversationId)).toEqual(pending)

    // The original owner resolves the approval on replica B.
    const resumed = await standardCommand(
      reader,
      conversationId,
      () => approval(reader).click(),
      'success',
      finalAnswer,
    )
    expect(resumed.body.runId).not.toEqual(interrupted.body.runId)
    expect(resumed.body.resume?.map((entry) => [entry.interruptId, entry.status])).toEqual([
      [interrupted.verified.interruptIds[0], 'resolved'],
    ])
    await expectFinalTextVisible(reader)
    await expect(reader.getByText(setup.childRuntimeName).first()).toBeVisible()
    await Promise.all([
      waitForArtifact(request, conversationId, REPORT_FILE),
      waitForArtifact(request, conversationId, NOTES_FILE),
    ])
    await expect
      .poll(() => databaseState(conversationId).skillExecutions, polling)
      .toBe(pending.skillExecutions + 1)
    const completed = databaseState(conversationId)
    expect(completed.counts.runs).toBe(pending.counts.runs + 1)
    const interruptedPhysical = pending.runs.find((run) => run.status === 'interrupted')
    expect(
      completed.runs.filter(
        (run) => run.status === 'completed' && run.parent_run_id === interruptedPhysical?.id,
      ),
    ).toHaveLength(1)
    const files = await versions(request, conversationId)

    const finalBubble = reader
      .locator('[data-moldy-message-role="assistant"]')
      .filter({ hasText: FINAL_TEXT })
      .last()
    const [feedback] = await Promise.all([
      reader.waitForResponse(
        (res) =>
          res.request().method() === 'POST' && new URL(res.url()).pathname.endsWith('/feedback'),
      ),
      finalBubble.getByRole('button', { name: /도움이 됨|Feedback Up/ }).click(),
    ])
    expect(feedback.status()).toBeLessThan(300)
    const messages = await savedMessages(request, conversationId)
    const finals = messages.filter((m) => m.role === 'assistant' && m.content === finalAnswer)
    expect(finals).toHaveLength(1)
    expect(finals[0].feedback).toMatchObject({ rating: 'up' })
    expect(messages.find((m) => m.id === original.id)).toMatchObject({
      role: 'user',
      content: oldQuestion,
      runtime_message_id: original.runtime_message_id,
    })
    // The branch picker's leaf advances as turns are appended. Look up the actual bookmarked
    // checkpoint to verify that its original messages remain readable across the cutover.
    const history = z
      .array(
        z.object({
          checkpoint: z.object({ checkpoint_id: z.string() }),
          values: z.unknown(),
        }),
      )
      .parse(
        await apiPostJson(
          request,
          `${base}/langgraph/threads/${conversationId}/history`,
          setup.csrfHeaders,
          { limit: 100 },
        ),
      )
    const originalCheckpoint = history.find(
      (entry) => entry.checkpoint.checkpoint_id === original.branch_checkpoint_id,
    )
    expect(inputHasExactHuman(originalCheckpoint?.values, oldQuestion)).toBe(true)

    await page.reload()
    await expectFinalTextVisible(page)
    await expect(page.getByText(setup.childRuntimeName).first()).toBeVisible()
    await expect(page.getByText(oldQuestion, { exact: true })).toBeVisible()
    await Promise.all([snapshotResponse(reader, conversationId, 'b'), reader.reload()])
    await expectFinalTextVisible(reader)
    expect(await versions(request, conversationId)).toEqual(files)
    expect(await savedMessages(request, conversationId)).toEqual(messages)
    expect(databaseState(conversationId)).toEqual(completed)
    expect(readerWrites).toEqual(['ag-ui'])
    expect(writes).toEqual(['run.start', 'ag-ui', 'ag-ui'])
    await testInfo.attach('cutover', {
      contentType: 'application/json',
      body: JSON.stringify({
        conversationId,
        historicalRun,
        publicRuns: [ordinary.body.runId, interrupted.body.runId, resumed.body.runId],
        persistedRuns: completed.runs,
        oldMessageId: original.id,
        pinnedCheckpoint: original.branch_checkpoint_id,
        feedbackId: finals[0].id,
        artifacts: files,
        writes,
        readerWrites,
      }),
    })
  } finally {
    await Promise.all([outsider.close(), replica.close()])
    await apiDeleteOk(request, `${API_BASE}/api/agents/${parentAgentId}`, setup.csrfHeaders)
    await apiDeleteOk(request, `${API_BASE}/api/agents/${setup.childAgentId}`, setup.csrfHeaders)
  }
})

function expectOrderedTurn(text: string, steer: string) {
  const original = text.indexOf('E2E visual stream fixture')
  const supplement = text.indexOf(steer)
  const followup = text.indexOf('일상을 도와드리는 비서예요')
  expect(original).toBeGreaterThanOrEqual(0)
  expect(supplement).toBeGreaterThan(original)
  expect(followup).toBeGreaterThan(supplement)
}

async function exportedTurn(page: Page, conversationPath: string, format: 'Markdown' | 'JSON') {
  const row = page.locator(`[data-chat-session-href="${conversationPath}"]`)
  await row.hover()
  await row.getByRole('button', { name: '대화 메뉴' }).click()
  await page.getByRole('menuitem', { name: '내보내기' }).click()
  const [download] = await Promise.all([
    page.waitForEvent('download'),
    page.getByRole('button', { name: new RegExp(format) }).click(),
  ])
  const path = await download.path()
  if (!path) throw new Error('Missing conversation download')
  return readFile(path, 'utf8')
}

test('preserves a paused goal, pending steer and queued input through an in-flight transport change', async ({
  browser,
  page,
  request,
}, testInfo) => {
  test.setTimeout(160_000)
  const primaryUrl = testInfo.project.use.baseURL
  if (!primaryUrl) throw new Error('The AG-UI gate needs a frontend baseURL')
  const setup = await setupLangGraphV3Agent(request)
  const { conversationId, parentAgentId, csrfHeaders } = setup
  const path = `/agents/${parentAgentId}/conversations/${conversationId}`
  const previousUrl = new URL(path, requiredEnvironment('E2E_AGUI_LEGACY_FRONTEND_URL')).href
  const base = `${API_BASE}/api/conversations/${conversationId}`
  const goalSchema = z.object({
    goal: z.object({
      id: z.string(),
      revision: z.number(),
      version: z.number(),
      status: z.string(),
      title: z.string(),
    }),
  })
  const steerSchema = z.object({
    id: z.string(),
    sequence: z.number(),
    client_request_id: z.string(),
    status: z.string(),
    run_id: z.string(),
    queued_input_id: z.string().nullable(),
  })
  const mutations = observeMutations(page, conversationId)
  try {
    const goalTitle = `목표 전환 ${randomUUID()}`
    const created = goalSchema.parse(
      await apiJson(
        await request.put(`${base}/goal`, {
          headers: csrfHeaders,
          data: {
            expected_revision: 0,
            title: goalTitle,
            criteria: [{ kind: 'manual', description: '검토 후 계속' }],
          },
        }),
        'create goal',
      ),
    )
    const paused = goalSchema.parse(
      await apiJson(
        await request.post(`${base}/goal/actions`, {
          headers: csrfHeaders,
          data: {
            expected_revision: created.goal.revision,
            action: 'pause',
          },
        }),
        'pause goal',
      ),
    )
    expect(paused.goal.status).toBe('paused')
    await page.goto(previousUrl)
    await expect(page.locator('#conversation-goal')).toContainText(goalTitle)
    const runId = await waitForV3Start(page, conversationId, () =>
      sendMessage(page, 'E2E_VISUAL_SLOW_STREAM'),
    )
    await expect(page.getByText(/E2E visual stream fixture/).first()).toBeVisible()
    const queueText = `대기 입력 ${randomUUID()}`
    // This action occurs on the v3 build while the enclosing gate has AG-UI enabled.
    const [queuedResponse] = await Promise.all([
      page.waitForResponse((res) => {
        if (
          parseConversationRunStartUrl(res.url(), API_BASE) !== conversationId ||
          commandMethod(res.request()) !== 'run.start'
        )
          return false
        const params = z
          .object({ params: z.object({ multitask_strategy: z.string(), input: z.unknown() }) })
          .safeParse(res.request().postDataJSON())
        return (
          params.success &&
          params.data.params.multitask_strategy === 'enqueue' &&
          inputHasExactHuman(params.data.params.input, queueText)
        )
      }),
      sendMessage(page, queueText),
    ])
    const { result: queued } = z
      .object({ result: z.object({ input_id: z.string(), run_id: z.null().nullish() }) })
      .parse(await apiJson(queuedResponse, 'v3 queued input'))
    const queuedIds = (await queueState(request, conversationId)).items.map((row) => row.id).sort()
    expect(queuedIds).toContain(queued.input_id)
    const runUrl = `${base}/runs/${runId}/steers`
    const steerText = `E2E_DAILY_GREETING 작업 중 보충 ${randomUUID()}`
    await page.locator('textarea[data-moldy-composer-input="true"]').last().fill(steerText)
    await page.locator('[data-moldy-queue-steer-new]').click()
    const [accepted] = await Promise.all([
      page.waitForResponse((res) => res.request().method() === 'POST' && res.url() === runUrl),
      page.locator('[data-moldy-run-steer-send]').click(),
    ])
    const steer = steerSchema.parse(await apiJson(accepted, 'steer receipt'))
    expect(steer).toMatchObject({ run_id: runId, status: 'pending', queued_input_id: null })
    await Promise.all([
      snapshotResponse(page, conversationId, 'a'),
      page.goto(new URL(path, primaryUrl).href),
    ])
    await expect(page.locator('#conversation-goal')).toContainText(goalTitle)
    await waitForRunStatus(request, conversationId, runId, 'completed')
    const readSteers = async () => z.array(steerSchema).parse(await apiGetJson(request, runUrl))
    await expect
      .poll(async () => (await readSteers()).map((item) => [item.id, item.status]), polling)
      .toEqual([[steer.id, 'applied']])
    const [applied] = await readSteers()
    expect(applied).toMatchObject({
      run_id: runId,
      queued_input_id: null,
      sequence: steer.sequence,
      client_request_id: steer.client_request_id,
    })
    const visibleReceipt = page
      .locator('[data-moldy-run-steer-status="applied"]')
      .filter({ hasText: steerText })
    const { metrics } = z
      .object({
        metrics: z.object({
          elapsed_ms: z.number().positive(),
          prompt_tokens: z.number(),
          completion_tokens: z.number(),
        }),
      })
      .parse(await apiGetJson(request, `${base}/runs/${runId}`))
    // The scripted initial reply uses 30 + 12 tokens and its follow-up uses 18 + 7.
    expect([metrics.prompt_tokens, metrics.completion_tokens]).toEqual([48, 19])
    const expectAppliedTurn = async (vote: 'up' | 'down') => {
      await expect(visibleReceipt).toBeVisible({ timeout: 30_000 })
      const bubble = page.locator('[data-moldy-message-role="user"]').filter({ hasText: steerText })
      await expect(bubble.getByText('보충', { exact: true })).toBeVisible()
      const timeline = page.locator('[data-moldy-message-role]')
      await expect
        .poll(async () => {
          const contents = await timeline.allTextContents()
          const original = contents.findIndex((text) => text.includes('E2E visual stream fixture'))
          const supplement = contents.findIndex((text) => text.includes(steerText))
          const followup = contents.findIndex((text) => text.includes('일상을 도와드리는 비서예요'))
          return original >= 0 && original < supplement && supplement < followup
        }, polling)
        .toBe(true)
      const replies = page.locator('[data-moldy-message-role="assistant"]')
      const initial = replies.filter({ hasText: 'E2E visual stream fixture' })
      const last = replies.filter({ hasText: '일상을 도와드리는 비서예요' })
      for (const reply of [initial, last]) {
        await expect(reply.getByRole('button', { name: '도움이 됨', exact: true })).toBeEnabled()
        await expect(reply.getByRole('button', { name: '도움이 안 됨', exact: true })).toBeEnabled()
      }
      await expect(initial.getByRole('button', { name: '재생성' })).toHaveCount(0)
      await expect(last.getByRole('button', { name: '재생성' })).toBeEnabled()
      await expect(initial.getByTestId('run-summary')).toHaveCount(0)
      await expect(last.getByTestId('run-summary')).toHaveAttribute('data-run-id', runId)
      await expect(last.getByTestId('run-summary')).toContainText(/\d초/)
      const tokens = { name: '토큰 사용량 보기' }
      await expect(initial.getByRole('button', tokens)).toHaveCount(0)
      await expect(last.getByRole('button', tokens)).toHaveText(
        String(metrics.prompt_tokens + metrics.completion_tokens),
      )
      const [reply, label] =
        vote === 'up' ? ([initial, '도움이 됨'] as const) : ([last, '도움이 안 됨'] as const)
      const [feedback] = await Promise.all([
        page.waitForResponse(
          (res) =>
            res.request().method() === 'POST' && new URL(res.url()).pathname.endsWith('/feedback'),
        ),
        reply.getByRole('button', { name: label, exact: true }).click(),
      ])
      expect(feedback.ok()).toBe(true)
    }
    await expectAppliedTurn('up')
    await page.goto(previousUrl)
    await expect(page.locator('#conversation-goal')).toContainText(goalTitle)
    await expectAppliedTurn('down')
    const rated = (await savedMessages(request, conversationId)).filter(
      (message) => message.feedback,
    )
    expect(rated.map((message) => message.feedback?.rating)).toEqual(['up', 'down'])
    expect(rated[0].content).toContain('E2E visual stream fixture')
    expect(rated[1].content).toContain('일상을 도와드리는 비서예요')
    expect(await readSteers()).toEqual([applied])
    const currentGoal = goalSchema.parse(await apiGetJson(request, `${base}/goal`))
    expect(currentGoal.goal).toEqual(paused.goal)
    const queue = await queueState(request, conversationId)
    expect(queue.items.map((item) => item.id).sort()).toEqual(queuedIds)
    const observed = databaseState(conversationId)
    expect(observed.runs.length).toBeLessThanOrEqual(2)
    expect(observed.inputs.map((item) => item.id).sort()).toEqual(
      queue.items.map((item) => item.id).sort(),
    )
    expect(mutations).toEqual(['run.start', 'run.start'])
    const markdown = await exportedTurn(page, path, 'Markdown')
    expectOrderedTurn(markdown, steerText)
    expect(markdown).toContain('· 보충 ·')
    const exported = z
      .object({
        messages: z.array(z.object({ content: z.string(), is_steer: z.boolean().optional() })),
      })
      .parse(JSON.parse(await exportedTurn(page, path, 'JSON')))
    expectOrderedTurn(exported.messages.map((m) => m.content).join('\n'), steerText)
    expect(exported.messages.filter((m) => m.is_steer).map((m) => m.content)).toEqual([steerText])

    const share = z
      .object({ share_token: z.string() })
      .parse(await apiPostJson(request, `${base}/share`, csrfHeaders))
    const visitor = await browser.newContext({ storageState: { cookies: [], origins: [] } })
    try {
      const shared = await visitor.newPage()
      await shared.goto(new URL(`/shared/${share.share_token}`, primaryUrl).href)
      await expect(shared.getByText('보충', { exact: true })).toBeVisible()
      await expect(async () => {
        expectOrderedTurn(await shared.locator('main').innerText(), steerText)
      }).toPass(polling)
    } finally {
      await visitor.close()
      await apiDeleteOk(request, `${base}/share`, csrfHeaders)
    }
    await testInfo.attach('steer-and-goal-cutover', {
      contentType: 'application/json',
      body: JSON.stringify({
        conversationId,
        runId,
        goalId: paused.goal.id,
        goalRevision: paused.goal.revision,
        steerId: steer.id,
        appliedRunId: applied.run_id,
        nextInputId: queued.input_id,
        physicalRuns: observed.runs,
      }),
    })
  } finally {
    await apiDeleteOk(request, `${API_BASE}/api/agents/${parentAgentId}`, csrfHeaders)
    await apiDeleteOk(request, `${API_BASE}/api/agents/${setup.childAgentId}`, csrfHeaders)
  }
})
