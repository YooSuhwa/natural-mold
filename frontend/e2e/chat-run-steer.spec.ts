import type { APIRequestContext, Page, Request } from '@playwright/test'

import { queueState, sendForStrategy } from './chat-message-queue-actions'
import { readAgUiRunInput } from './helpers/ag-ui-run-receipt'
import {
  API_BASE,
  apiDeleteOk,
  apiGetJson,
  expect,
  isRecord,
  test,
} from './fixtures'
import {
  approveExecuteInSkill,
  records,
  sendMessageForRun,
  setupLangGraphV3Agent,
  waitForRunStatus,
} from './langgraph-v3-helpers'

const delegatedToolCallId = 'call_e2e_langgraph_v3_subagent'

function steerControls(request: Request) {
  const props = readAgUiRunInput(request)?.forwardedProps
  const moldy = isRecord(props) ? props.moldy : null
  return isRecord(moldy) && moldy.operation === 'steer' ? moldy : null
}

async function rootMessages(request: APIRequestContext, conversationId: string) {
  const envelope = await apiGetJson(
    request, `${API_BASE}/api/conversations/${conversationId}/messages`,
  )
  if (!isRecord(envelope)) throw new Error('Missing authorized transcript')
  return records(envelope.messages, 'root checkpoint messages')
}

async function submitSteer(
  page: Page,
  request: APIRequestContext,
  runUrl: string,
  text: string,
  status: 'pending' | 'held' = 'pending',
) {
  const composer = page.locator('textarea[data-moldy-composer-input="true"]').last()
  await composer.fill(text)
  // "지금 반영" opens the choice; the running work takes the instruction.
  const apply = page.locator('[data-moldy-queue-steer-new]')
  await expect(apply).toBeEnabled({ timeout: 15_000 })
  await apply.click()
  const controlUrl = runUrl.replace(/\/runs\/[^/]+\/steers$/, '/ag-ui/runs')
  const [response] = await Promise.all([
    page.waitForResponse(
      (res) =>
        res.request().method() === 'POST' && res.url() === controlUrl && !!steerControls(res.request()),
      { timeout: 15_000 },
    ),
    page.locator('[data-moldy-run-steer-send]').click({ timeout: 15_000 }),
  ])
  const controls = steerControls(response.request())
  if (!controls || typeof controls.requestId !== 'string') throw new Error('Missing steer command')
  expect(response.ok()).toBeTruthy()
  expect(await response.headerValue('content-type')).toContain('text/event-stream')
  await expect(composer).toHaveValue('')
  const receipt = records(await apiGetJson(request, runUrl), 'run steers').find(
    (row) => row.client_request_id === controls.requestId,
  )
  if (!receipt) throw new Error('Missing accepted steer receipt')
  expect(receipt).toMatchObject({
    status:
      status === 'pending' ? expect.stringMatching(/^(pending|applied)$/) : status,
    text,
    client_request_id: controls.requestId,
  })
  return { receipt, controlUrl, submitted: response.request().postDataJSON() }
}

test.describe('same-run chat instructions', () => {
  test('receives two ordered instructions during a tool call and applies them once on the original run', async ({
    page,
    request,
  }) => {
    test.setTimeout(120_000)
    const setup = await setupLangGraphV3Agent(request)
    const base = `${API_BASE}/api/conversations/${setup.conversationId}`
    const firstText = 'Scope the current task to domestic suppliers.'
    const secondText = 'E2E_DAILY_GREETING please use the daily greeting.'
    const runStarts: string[] = []
    page.on('request', (req) => {
      const run = readAgUiRunInput(req, setup.conversationId)
      if (run && !run.resume?.length && !steerControls(req)) {
        runStarts.push(req.url())
      }
    })
    try {
      await page.goto(`/agents/${setup.parentAgentId}/conversations/${setup.conversationId}`)
      const runId = await sendMessageForRun(
        page,
        setup.conversationId,
        `E2E_LANGGRAPH_V3 slow_subagent=true subagent=${setup.childRuntimeName}`,
      )
      const runUrl = `${base}/runs/${runId}/steers`
      // The child tool appears in the live transcript before its delayed result returns.
      await expect(
        page
          .locator('.moldy-tool-pill')
          .getByText('E2E_SUBAGENT_SLOW summarize scoped LangGraph v3 work.', { exact: true })
          .first(),
      ).toBeVisible({ timeout: 30_000 })
      const first = await submitSteer(page, request, runUrl, firstText)
      const second = await submitSteer(page, request, runUrl, secondText)
      await expect(
        page.locator('[data-moldy-run-steer-status="pending"]').filter({ hasText: secondText }),
      ).toBeVisible()
      expect(first.receipt.run_id).toBe(runId)
      expect(second.receipt.run_id).toBe(runId)
      const duplicate = await request.post(first.controlUrl, {
        data: first.submitted,
        headers: setup.csrfHeaders,
      })
      expect(duplicate.ok()).toBeTruthy()
      const events = (await duplicate.text()).split('\n').flatMap((line) =>
        line.startsWith('data: ') ? [JSON.parse(line.slice(6))] : [],
      )
      expect(events).toContainEqual(expect.objectContaining({
        type: 'CUSTOM', name: 'moldy.command_receipt',
        value: expect.objectContaining({ receiptId: first.receipt.id }),
      }))
      await waitForRunStatus(request, setup.conversationId, runId, 'completed')
      // The scripted provider emits this specific response only when it sees the second instruction.
      await expect(page.getByText(/안녕하세요! 일상을 도와드리는 비서예요/)).toBeVisible()
      const messages = await rootMessages(request, setup.conversationId)
      const toolIndex = messages.findIndex((m) => m.tool_call_id === delegatedToolCallId)
      expect(toolIndex).toBeGreaterThanOrEqual(0)
      expect(JSON.stringify(messages[toolIndex].content)).toContain('scoped tools indexed')
      const applied = messages.filter((m) => m.content === firstText || m.content === secondText)
      expect(applied.map((m) => m.content)).toEqual([firstText, secondText])
      expect(messages.indexOf(applied[0])).toBeGreaterThan(toolIndex)
      expect(
        records(await apiGetJson(request, runUrl), 'run steers').map((s) => [
          s.id,
          s.status,
          s.queued_input_id,
        ]),
      ).toEqual([
        [first.receipt.id, 'applied', null],
        [second.receipt.id, 'applied', null],
      ])
      await page.reload()
      const restored = page.locator('[data-moldy-run-steer-status="applied"]')
      await expect(restored.filter({ hasText: firstText })).toHaveCount(1)
      await expect(restored.filter({ hasText: secondText })).toHaveCount(1)
      expect(runStarts).toHaveLength(1)
    } finally {
      await apiDeleteOk(request, `${API_BASE}/api/agents/${setup.parentAgentId}`, setup.csrfHeaders)
      await apiDeleteOk(request, `${API_BASE}/api/agents/${setup.childAgentId}`, setup.csrfHeaders)
    }
  })

  test('keeps Enter queued while applying a final-response instruction on the original run', async ({
    page,
    request,
  }) => {
    test.setTimeout(120_000)
    const setup = await setupLangGraphV3Agent(request)
    const base = `${API_BASE}/api/conversations/${setup.conversationId}`
    const lateText = 'Follow up on domestic distributors.'
    try {
      await page.goto(`/agents/${setup.parentAgentId}/conversations/${setup.conversationId}`)
      const runId = await sendMessageForRun(page, setup.conversationId, 'E2E_VISUAL_SLOW_STREAM')
      const runUrl = `${base}/runs/${runId}/steers`
      // Submit during the final answer, before the graph commits its terminal boundary.
      await expect(page.getByText(/E2E visual stream fixture/).first()).toBeVisible({
        timeout: 30_000,
      })
      const queued = await sendForStrategy(page, 'A separate next request.', 'enqueue')
      expect(queued.runId).toBeNull()
      const nextInputId = queued.inputId
      const late = await submitSteer(page, request, runUrl, lateText)
      await waitForRunStatus(request, setup.conversationId, runId, 'completed')
      await expect
        .poll(async () =>
          records(await apiGetJson(request, runUrl), 'run steers').map((s) => [s.id, s.status]),
        )
        .toEqual([[late.receipt.id, 'applied']])
      await page.reload()
      await expect(
        page.locator('[data-moldy-run-steer-status="applied"]').filter({ hasText: lateText }),
      ).toHaveCount(1)
      const [applied] = records(await apiGetJson(request, runUrl), 'run steers')
      expect(applied.queued_input_id).toBeNull()
      const messages = await rootMessages(request, setup.conversationId)
      expect(messages.filter((message) => message.content === lateText)).toHaveLength(1)
      const queuedItem = async () =>
        (await queueState(request, setup.conversationId)).items.filter(
          (row) => row.id === nextInputId,
        )
      await expect
        .poll(queuedItem, { timeout: 30_000 })
        .toMatchObject([{ status: 'claimed', run_id: expect.any(String) }])
      const [{ run_id: nextRunId }] = await queuedItem()
      if (!nextRunId || nextRunId === runId) throw new Error('Expected a separate queued run')
      await waitForRunStatus(request, setup.conversationId, nextRunId, 'completed')
    } finally {
      await apiDeleteOk(request, `${API_BASE}/api/agents/${setup.parentAgentId}`, setup.csrfHeaders)
      await apiDeleteOk(request, `${API_BASE}/api/agents/${setup.childAgentId}`, setup.csrfHeaders)
    }
  })
  test('preserves the pending approval against a same-run instruction', async ({
    page,
    request,
  }) => {
    test.setTimeout(120_000)
    const setup = await setupLangGraphV3Agent(request)
    const base = `${API_BASE}/api/conversations/${setup.conversationId}`
    try {
      await page.goto(`/agents/${setup.parentAgentId}/conversations/${setup.conversationId}`)
      const runId = await sendMessageForRun(page, setup.conversationId, 'E2E_HITL_APPROVAL')
      await waitForRunStatus(request, setup.conversationId, runId, 'interrupted')
      const approval = page.getByTestId('approval-approve-button').last()
      await expect(approval).toBeVisible()
      await expect(page.locator('[data-moldy-run-steer-send]:enabled')).toHaveCount(0)
      const runUrl = `${base}/runs/${runId}/steers`
      await submitSteer(page, request, runUrl, 'This must wait for approval.', 'held')
      await page.reload()
      await expect(approval).toBeVisible()
      const resumedRunId = await approveExecuteInSkill(page)
      await waitForRunStatus(request, setup.conversationId, resumedRunId, 'completed')
      // ...and the run that resumes it applies it.
      await expect
        .poll(
          async () => {
            const rows = await apiGetJson(request, `${base}/runs/${resumedRunId}/steers`)
            return Array.isArray(rows) ? rows.map((row) => row.status) : rows
          },
          { timeout: 15_000 },
        )
        .toEqual(['applied'])
    } finally {
      await apiDeleteOk(request, `${API_BASE}/api/agents/${setup.parentAgentId}`, setup.csrfHeaders)
      await apiDeleteOk(request, `${API_BASE}/api/agents/${setup.childAgentId}`, setup.csrfHeaders)
    }
  })
})
