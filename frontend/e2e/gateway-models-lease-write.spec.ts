import { execFileSync } from 'node:child_process'
import path from 'node:path'
import type { APIRequestContext, Page } from '@playwright/test'
import { z } from 'zod'
import ko from '../messages/ko.json'

import {
  API_BASE,
  apiDeleteOk,
  apiGetJson,
  apiJson,
  apiPostJson,
  expect,
  loginApi,
  test,
} from './fixtures'
import { sendMessageForRun, waitForRunStatus } from './langgraph-v3-helpers'
import { purgeAgent } from './helpers/agent-purge'
import { acceptedPhysicalRun, readAgUiRunInput } from './helpers/ag-ui-run-receipt'
import {
  readAgUiSnapshot,
  readOwnedChatMessages,
  resultsForStoredToolCall,
  snapshotToolCalls,
} from './helpers/chat-history-evidence'
import {
  answer,
  followUp,
  question,
  startLeaseWriteServer,
  submit,
  title,
} from './helpers/gateway-lease-server'

const ready = { timeout: 45_000 }
const resource = z.object({ id: z.string().uuid() })
const key = 'chat.execution_contract'
const settings = z.object({
  updated_at: z.string(),
  features: z.array(
    z.object({
      key: z.string(),
      stored: z.boolean().nullable(),
      value: z.boolean(),
      source: z.string(),
    }),
  ),
})
const approval = resource.extend({
  conversation_id: z.string().nullable(),
  agent_id: z.string().nullable(),
  status: z.string(),
  decided_at: z.string().nullable(),
  actions: z.array(z.object({ name: z.string(), args: z.unknown() })),
})

async function approvals(
  request: APIRequestContext,
  conversation: string,
  status: 'pending' | 'done',
) {
  const page = await apiGetJson(request, API_BASE + '/api/approvals?status=' + status)
  return z
    .object({ items: z.array(approval) })
    .parse(page)
    .items.filter((row) => row.conversation_id === conversation)
}

const forModel = '요청이 처리됐을 수 있습니다. 다시 보내기 전에 결과를 확인하고'
const notice = '요청이 처리됐을 수 있습니다. 다시 보내기 전에 결과를 확인해 주세요.'

function paths(tenant: string, org: string, ...ids: string[]) {
  const backend = process.env.MOLDY_BACKEND_SOURCE_ROOT
  if (!backend) throw new Error('An isolated backend checkout is required')
  const raw = execFileSync(
    process.env.MOLDY_GATE_PYTHON ?? path.join(backend, '.venv/bin/python'),
    [path.join(backend, 'scripts/e2e_gateway_lease.py'), tenant, org, ...ids],
    { encoding: 'utf8' },
  )
  return z
    .array(
      z.object({
        path: z.string().nullable(),
        fallback: z.string().nullable(),
        contract: z.number().nullable(),
        receipts: z.array(
          z.object({
            call: z.string(),
            resource: z.string(),
            effect: z.string(),
            status: z.string(),
            outcome: z.string(),
            approval: z.string().uuid(),
            asked: z.string().uuid(),
            grant: z.string(),
            binding: z.enum(['direct', 'recovery']),
          }),
        ),
      }),
    )
    .parse(JSON.parse(raw))
}

test('기본 설정에서 승인한 신청서의 응답이 끊기면 승인 기록과 확인 안내를 남기고 다시 보내지 않는다', async ({
  request,
  page,
}) => {
  await verifyWrite(page, request, 'default', 'lost')
})

test('승인한 신청서의 응답이 끊겨도 lease 대화는 확인 안내를 저장하고 신청서를 다시 보내지 않는다', async ({
  request,
  page,
}) => {
  await verifyWrite(page, request, 'lease', 'lost')
})

test('승인한 신청서를 받은 서버가 503으로 답하면 lease 대화는 확인 안내와 승인 이력을 남기고 계속된다', async ({
  request,
  page,
}) => {
  await verifyWrite(page, request, 'lease', 503)
})

async function verifyWrite(
  page: Page,
  request: APIRequestContext,
  mode: 'default' | 'lease',
  reply: 'lost' | 503,
) {
  test.setTimeout(220_000)
  const lost = reply === 'lost'
  const headers = await loginApi(request)
  const get = (route: string) => apiGetJson(request, API_BASE + route)
  const post = (route: string, data?: Record<string, unknown>) =>
    apiPostJson(request, API_BASE + route, headers, data)
  const org = z
    .array(resource.extend({ tenant_id: z.string().uuid(), is_active: z.boolean() }))
    .parse(await get('/api/me/organizations'))
    .find((item) => item.is_active)
  if (!org) throw new Error('The isolated organization is missing')
  expect(paths(org.tenant_id, org.id)).toEqual([])
  const featurePath = '/api/orgs/' + org.id + '/features'
  const read = async () => {
    const view = settings.parse(await get(featurePath))
    const row = view.features.find((item) => item.key === key)
    if (!row) throw new Error('Missing chat execution protection setting')
    return { row, version: view.updated_at }
  }
  const update = async (value: boolean | null) => {
    const before = await read()
    const response = await request.put(API_BASE + featurePath + '/' + key, {
      headers: { ...headers, 'If-Match': JSON.stringify(before.version) },
      data: { value },
    })
    await apiJson(response, 'Save organization chat protection')
    return (await read()).row
  }
  const original = await read()
  expect(original.row.value).toBe(true)
  const fixture = await startLeaseWriteServer(reply)
  const cleanup: Array<() => Promise<void>> = [fixture.close]
  try {
    if (mode === 'lease') {
      cleanup.push(async () => {
        expect(await update(original.row.stored)).toEqual(original.row)
      })
      expect(await update(false)).toMatchObject({ value: false, stored: false })
    } else {
      expect(original.row).toMatchObject({ stored: null, source: 'default' })
    }
    const create = async (route: string, data: Record<string, unknown>) =>
      resource.parse(await post(route, data)).id
    const credential = await create('/api/credentials', {
      name: '신청서 전용 가상 모델',
      definition_key: 'openai_compatible',
      data: { api_key: fixture.apiKey, base_url: fixture.baseUrl },
    })
    cleanup.push(() => apiDeleteOk(request, API_BASE + '/api/credentials/' + credential, headers))
    const register = async (name: string, label: string) => {
      const id = await create('/api/models', {
        provider: 'openai_compatible',
        model_name: name + '-' + credential.slice(0, 8),
        display_name: label,
        source: 'manual',
        base_url: fixture.baseUrl,
        supports_function_calling: true,
        context_window: 32000,
        default_credential_id: credential,
      })
      cleanup.push(async () => {
        await expect
          .poll(
            async () =>
              (await request.delete(API_BASE + '/api/models/' + id, { headers })).status(),
            ready,
          )
          .toBe(204)
      })
      return id
    }
    const model = await register('lease-application', '신청서 확인')
    const backups = mode === 'lease' ? [await register('lease-fallback', '예비 신청서 확인')] : []
    const server = await create('/api/mcp-servers', {
      name: '교육 신청',
      transport: 'streamable_http',
      url: fixture.mcp,
    })
    const serverPath = '/api/mcp-servers/' + server
    cleanup.push(() => apiDeleteOk(request, API_BASE + serverPath, headers))
    const listing = z
      .object({
        tools: z.array(
          resource.extend({
            name: z.string(),
            pending_version: z.object({ fingerprint: z.string() }).nullable(),
          }),
        ),
      })
      .parse(await post(serverPath + '/discover'))
    const tool = listing.tools.find((t) => t.name === submit)
    if (!tool?.pending_version) throw new Error('Missing local application tool for review')
    await post(serverPath + '/tools/' + tool.id + '/review', {
      decision: 'approve',
      fingerprint: tool.pending_version.fingerprint,
    })
    const agent = await create('/api/agents', {
      name: '교육 신청 도우미',
      model_id: model,
      ...(mode === 'lease' && { model_fallback_ids: backups }),
      system_prompt: '신청서 제출 전에 사용자에게 확인을 요청하세요.',
      mcp_tool_ids: [tool.id],
      runtime_policy: { version: 1, tool_approval: { paths: { chat: 'ask_all' } } },
    })
    cleanup.push(() => purgeAgent(request, headers, agent))
    const agentPath = '/api/agents/' + agent
    expect(await get(agentPath)).toMatchObject({ model_fallback_ids: backups })
    const memory = await request.patch(API_BASE + agentPath + '/memory-settings', {
      headers,
      data: { memory_policy_override: 'off' },
    })
    expect(await apiJson(memory, 'Disable memory writing for this new test agent')).toMatchObject({
      memory_policy_override: 'off',
    })
    const chat = await create(agentPath + '/conversations', { title: '교육 신청 결과' })
    const initial =
      mode === 'lease'
        ? { path: 'lease', fallback: null, contract: null, receipts: [] }
        : { path: 'ordinary', fallback: 'checkpoint_recovery', contract: 1, receipts: [] }
    await page.goto('/agents/' + agent + '/conversations/' + chat)
    const first = await sendMessageForRun(page, chat, question)
    await waitForRunStatus(request, chat, first, 'interrupted')
    expect(paths(org.tenant_id, org.id, chat, first)).toEqual([initial])
    const card = page.getByTestId('approval-action-0')
    await expect(
      page.locator('[data-moldy-message-role="user"]').getByText(question, { exact: true }),
    ).toBeVisible(ready)
    await expect(card).toContainText('도구 사용 승인이 필요합니다', ready)
    await expect(card.getByTestId('approval-approve-button')).toBeVisible(ready)
    await expect(card.getByRole('button', { name: '수정', exact: true })).toHaveCount(0)
    const pending = await readAgUiSnapshot(request, chat)
    expect(pending.raw).toMatchObject({
      runStatus: 'interrupted',
      physicalInterruptRunId: first,
    })
    const awaiting = snapshotToolCalls(pending.messages).filter((entry) =>
      entry.function.name.endsWith(submit),
    )
    expect(awaiting).toHaveLength(1)
    const [call] = awaiting
    if (!call) throw new Error('The approval must name the application tool')
    expect(JSON.parse(call.function.arguments)).toEqual({ course: title })
    const waiting = await approvals(request, chat, 'pending')
    expect(waiting).toMatchObject([
      {
        agent_id: agent,
        status: 'pending',
        decided_at: null,
        actions: [{ name: call.function.name, args: { course: title } }],
      },
    ])
    const [approvalRequest] = waiting
    const [proposal] = fixture.proposals
    if (!approvalRequest || !proposal) throw new Error('Missing request or original proposal')
    expect(fixture.proposals).toEqual([proposal])
    expect(fixture.submitted).toEqual([])
    const [response] = await Promise.all([
      page.waitForResponse((r) => Boolean(readAgUiRunInput(r.request(), chat)?.resume?.length)),
      card.getByTestId('approval-approve-button').click(),
    ])
    const resumed = await acceptedPhysicalRun(request, response)
    const state = lost ? 'failed' : 'completed'
    const resumedRun = () => get('/api/conversations/' + chat + '/runs/' + resumed)
    const expectedRun = {
      parent_run_id: first,
      source: 'resume',
      status: state,
      ...(lost && { error_code: 'recovery_effect_unconfirmed' }),
    }
    await waitForRunStatus(request, chat, resumed, state, 70_000)
    expect(await resumedRun()).toMatchObject(expectedRun)
    const dispatched = {
      ...initial,
      fallback: mode === 'lease' ? null : 'execution_receipt',
      receipts: [
        {
          call: proposal,
          resource: 'mcp:' + tool.id,
          effect: 'external_write',
          status: lost ? 'started' : 'completed',
          outcome: lost ? 'unknown' : 'tool_error',
          approval: approvalRequest.id,
          asked: first,
          grant: 'consumed',
          binding: mode === 'lease' ? 'direct' : 'recovery',
        },
      ],
    }
    expect(paths(org.tenant_id, org.id, chat, resumed)).toEqual([dispatched])
    expect(await approvals(request, chat, 'pending')).toEqual([])
    const decided = await approvals(request, chat, 'done')
    expect(decided).toEqual([
      { ...approvalRequest, status: 'approved', decided_at: expect.any(String) },
    ])
    expect(fixture.submitted).toEqual([{ course: title }])
    const warning = page.getByText(ko.chat.page.recovery.recovery_effect_unconfirmed, {
      exact: true,
    })
    const assistants = page.locator('[data-moldy-message-role="assistant"]')
    const approved = assistants.getByText('승인됨', { exact: true })
    const proposalMessage = assistants.filter({ has: page.getByText('승인됨', { exact: true }) })
    const announcement = page.getByRole('status').filter({ hasText: /^승인됨$/ })
    const verifyDecision = async (live: boolean) => {
      await expect(approved).toHaveCount(1, ready)
      await expect(approved).toBeVisible(ready)
      await expect(announcement).toHaveCount(live ? 1 : 0, ready)
      await expect(page.getByTestId('approval-approve-button')).toHaveCount(0, ready)
      if (lost) {
        await expect(proposalMessage).toHaveCount(1, ready)
        await expect(
          proposalMessage.getByRole('button', { name: '재생성', exact: true }),
        ).toHaveCount(0, ready)
      }
    }
    const answerText = page.getByText(answer, { exact: true })
    const reminder = page.getByText(notice, { exact: true })
    const verifyScreen = async (live: boolean) => {
      if (lost) {
        await expect(warning).toBeVisible(ready)
        await expect(page.getByRole('button', { name: '다시 시도', exact: true })).toHaveCount(0)
        await expect(answerText).toHaveCount(0)
      } else {
        await expect(answerText).toBeVisible(ready)
        await expect(reminder).toBeVisible(ready)
        await expect(warning).toHaveCount(0)
      }
      await verifyDecision(live)
    }
    await verifyScreen(true)
    const saved = await readAgUiSnapshot(request, chat)
    const retained = resultsForStoredToolCall(await readOwnedChatMessages(request, chat), proposal)
    const results = saved.messages.filter((message) => message.role === 'tool')
    const issued = snapshotToolCalls(saved.messages).filter((entry) =>
      entry.function.name.endsWith(submit),
    )
    expect(issued).toEqual([call])
    const issuer = saved.messages.find(
      (m) => m.role === 'assistant' && m.toolCalls?.some((t) => t.id === call.id),
    )
    if (!issuer) throw new Error('Missing assistant message for the approved application')
    const verifyIssuer = (links: typeof saved.links) => {
      const matching = links.filter((link) => link.messageId === issuer.id)
      expect(matching).toHaveLength(1)
      expect(matching[0]).toMatchObject({ physicalRunId: first })
      if (lost) expect(matching[0]).toHaveProperty('unconfirmedEffect', true)
      else expect(matching[0]).not.toHaveProperty('unconfirmedEffect')
    }
    verifyIssuer(saved.links)
    expect(saved.raw.approvalDecisions).toEqual([
      expect.objectContaining({
        messageId: issuer.id,
        toolCallId: call.id,
        physicalRunId: first,
        decision: 'approve',
      }),
    ])
    expect(fixture.proposals).toEqual([proposal])
    if (lost) {
      expect(saved.raw).toMatchObject({
        runStatus: 'failed',
        errorCode: 'recovery_effect_unconfirmed',
        failedPhysicalRunId: resumed,
        interrupts: [],
      })
      expect(fixture.modelResults).toEqual([])
      expect(retained).toEqual([])
      expect(results).toEqual([])
    } else {
      expect(fixture.modelResults).toContainEqual(expect.stringContaining(forModel))
      expect(fixture.modelResults).toContainEqual(expect.stringContaining('HTTP 503'))
      expect(retained).toEqual([expect.stringContaining(forModel)])
      expect(retained).toEqual([expect.stringContaining('HTTP 503')])
      expect(
        results.map(({ toolCallId, content, metadata }) => ({ toolCallId, content, metadata })),
      ).toEqual([
        {
          toolCallId: call.id,
          content: notice,
          metadata: { moldy: { isError: true, writeFailure: 'unconfirmed' } },
        },
      ])
    }
    await page.reload()
    await verifyScreen(false)
    if (!lost) {
      await expect(
        page.getByText(ko.chat.toolCall.skillExecution.failed, { exact: true }),
      ).toBeVisible(ready)
      await page.getByRole('button', { name: '패널에서 열기', exact: true }).click()
      const result = page
        .locator('section')
        .filter({ has: page.getByRole('heading', { name: '결과', exact: true }) })
      await expect(result.getByText(notice, { exact: true })).toBeVisible(ready)
      await page.reload()
    }
    const next = await sendMessageForRun(page, chat, followUp)
    expect([first, resumed]).not.toContain(next)
    await waitForRunStatus(request, chat, next, 'completed')
    expect(paths(org.tenant_id, org.id, chat, first, resumed, next)).toEqual([
      initial,
      dispatched,
      initial,
    ])
    await page.reload()
    await expect(
      page.locator('[data-moldy-message-role="assistant"]').getByText(title, { exact: true }),
    ).toBeVisible(ready)
    await verifyDecision(false)
    if (lost) {
      await expect(answerText).toHaveCount(0)
      await expect(
        assistants
          .filter({ has: page.getByText(title, { exact: true }) })
          .getByRole('button', { name: '재생성', exact: true }),
      ).toBeVisible(ready)
    } else await expect(reminder).toBeVisible(ready)
    const restored = await readAgUiSnapshot(request, chat)
    verifyIssuer(restored.links)
    expect(restored.raw.approvalDecisions).toEqual(saved.raw.approvalDecisions)
    expect(
      snapshotToolCalls(restored.messages).filter((entry) => entry.function.name.endsWith(submit)),
    ).toEqual(issued)
    expect(restored.messages.filter((message) => message.role === 'tool')).toEqual(results)
    expect(resultsForStoredToolCall(await readOwnedChatMessages(request, chat), proposal)).toEqual(
      lost ? [expect.stringContaining(forModel)] : retained,
    )
    expect(fixture.modelResults).toContainEqual(expect.stringContaining(forModel))
    expect(await resumedRun()).toMatchObject(expectedRun)
    expect(await approvals(request, chat, 'pending')).toEqual([])
    expect(await approvals(request, chat, 'done')).toEqual(decided)
    expect(fixture.proposals).toEqual([proposal])
    expect(fixture.submitted).toEqual([{ course: title }])
  } finally {
    const errors: unknown[] = []
    for (const remove of cleanup.reverse()) {
      try {
        await remove()
      } catch (error) {
        errors.push(error)
      }
    }
    if (errors.length)
      throw new AggregateError(errors, 'The isolated chat fixtures must be restored')
  }
}
