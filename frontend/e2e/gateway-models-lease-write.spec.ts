import { execFileSync } from 'node:child_process'
import path from 'node:path'
import { z } from 'zod'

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
    z.object({ key: z.string(), stored: z.boolean().nullable(), value: z.boolean() }),
  ),
})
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
      }),
    )
    .parse(JSON.parse(raw))
}

test('승인한 신청서의 응답이 끊겨도 lease 대화는 확인 안내를 저장하고 신청서를 다시 보내지 않는다', async ({
  request,
  page,
}) => {
  test.setTimeout(220_000)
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
  const fixture = await startLeaseWriteServer()
  const cleanup: Array<() => Promise<void>> = [fixture.close]
  try {
    cleanup.push(async () => {
      expect(await update(original.row.stored)).toEqual(original.row)
    })
    expect(await update(false)).toMatchObject({ value: false, stored: false })
    const create = async (route: string, data: Record<string, unknown>) =>
      resource.parse(await post(route, data)).id
    const credential = await create('/api/credentials', {
      name: '신청서 전용 가상 모델',
      definition_key: 'openai_compatible',
      data: { api_key: fixture.apiKey, base_url: fixture.baseUrl },
    })
    cleanup.push(() => apiDeleteOk(request, API_BASE + '/api/credentials/' + credential, headers))
    const model = await create('/api/models', {
      provider: 'openai_compatible',
      model_name: 'lease-application-' + credential.slice(0, 8),
      display_name: '신청서 확인',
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
            (await request.delete(API_BASE + '/api/models/' + model, { headers })).status(),
          ready,
        )
        .toBe(204)
    })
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
      system_prompt: '신청서 제출 전에 사용자에게 확인을 요청하세요.',
      mcp_tool_ids: [tool.id],
      runtime_policy: { version: 1, tool_approval: { paths: { chat: 'ask_all' } } },
    })
    cleanup.push(() => purgeAgent(request, headers, agent))
    const agentPath = '/api/agents/' + agent
    const memory = await request.patch(API_BASE + agentPath + '/memory-settings', {
      headers,
      data: { memory_policy_override: 'off' },
    })
    expect(await apiJson(memory, 'Disable memory writing for this new test agent')).toMatchObject({
      memory_policy_override: 'off',
    })
    const chat = await create(agentPath + '/conversations', { title: '교육 신청 결과' })
    const leased = { path: 'lease', fallback: null, contract: null }
    await page.goto('/agents/' + agent + '/conversations/' + chat)
    const first = await sendMessageForRun(page, chat, question)
    await waitForRunStatus(request, chat, first, 'interrupted')
    expect(paths(org.tenant_id, org.id, chat, first)).toEqual([leased])
    const card = page.getByTestId('approval-action-0')
    await expect(
      page.locator('[data-moldy-message-role="user"]').getByText(question, { exact: true }),
    ).toBeVisible(ready)
    await expect(card).toContainText('도구 사용 승인이 필요합니다', ready)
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
    expect(fixture.submitted).toEqual([])
    const [response] = await Promise.all([
      page.waitForResponse((r) => Boolean(readAgUiRunInput(r.request(), chat)?.resume?.length)),
      card.getByTestId('approval-approve-button').click(),
    ])
    const resumed = await acceptedPhysicalRun(request, response)
    await waitForRunStatus(request, chat, resumed, 'completed', 70_000)
    expect(paths(org.tenant_id, org.id, chat, resumed)).toEqual([leased])
    expect(await get('/api/conversations/' + chat + '/runs/' + resumed)).toMatchObject({
      parent_run_id: first,
      source: 'resume',
      status: 'completed',
    })
    expect(fixture.submitted).toEqual([{ course: title }])
    expect(fixture.modelResults).toContainEqual(expect.stringContaining(forModel))
    await expect(page.getByText(answer, { exact: true })).toBeVisible(ready)
    const approved = page
      .locator('[data-moldy-message-role="assistant"]')
      .getByText('승인됨', { exact: true })
    await expect(approved).toBeVisible(ready)
    await expect(page.getByRole('status').filter({ hasText: /^승인됨$/ })).toHaveCount(1, ready)
    await expect(card.getByTestId('approval-approve-button')).toHaveCount(0, ready)
    await expect.soft(page.getByText(notice, { exact: true })).toBeVisible(ready)
    const saved = await readAgUiSnapshot(request, chat)
    expect(saved.raw.approvalDecisions).toEqual([
      expect.objectContaining({ toolCallId: call.id, physicalRunId: first, decision: 'approve' }),
    ])
    const retained = await readOwnedChatMessages(request, chat)
    const results = saved.messages.filter((message) => message.role === 'tool')
    const issued = snapshotToolCalls(saved.messages).filter((entry) =>
      entry.function.name.endsWith(submit),
    )
    expect
      .soft({
        proposed: fixture.proposals.length,
        retained: fixture.proposals.flatMap((id) => resultsForStoredToolCall(retained, id)),
        approved: issued.map((entry) => entry.id === call.id),
        results: results.map((message) => ({
          approved: message.toolCallId === call.id,
          content: message.content,
          metadata: message.metadata,
        })),
      })
      .toEqual({
        proposed: 1,
        retained: [expect.stringContaining(forModel)],
        approved: [true],
        results: [
          {
            approved: true,
            content: notice,
            metadata: { moldy: { isError: true, writeFailure: 'disconnected' } },
          },
        ],
      })
    await page.reload()
    await expect(page.getByText(answer, { exact: true })).toBeVisible(ready)
    await expect(approved).toBeVisible(ready)
    await expect(page.getByText(notice, { exact: true })).toBeVisible(ready)
    await expect(page.getByText('응답 전에 연결이 끊김', { exact: true })).toBeVisible(ready)
    await page.getByRole('button', { name: '패널에서 열기', exact: true }).click()
    const result = page
      .locator('section')
      .filter({ has: page.getByRole('heading', { name: '결과', exact: true }) })
    await expect(result.getByText(notice, { exact: true })).toBeVisible(ready)
    await page.reload()
    const next = await sendMessageForRun(page, chat, followUp)
    await waitForRunStatus(request, chat, next, 'completed')
    expect(paths(org.tenant_id, org.id, chat, next)).toEqual([leased])
    await page.reload()
    await expect(
      page.locator('[data-moldy-message-role="assistant"]').getByText(title, { exact: true }),
    ).toBeVisible(ready)
    await expect(approved).toBeVisible(ready)
    await expect(page.getByText(notice, { exact: true })).toBeVisible(ready)
    const restored = await readAgUiSnapshot(request, chat)
    expect(restored.raw.approvalDecisions).toEqual(saved.raw.approvalDecisions)
    expect(
      snapshotToolCalls(restored.messages).filter((entry) => entry.function.name.endsWith(submit)),
    ).toEqual(issued)
    expect(restored.messages.filter((message) => message.role === 'tool')).toEqual(results)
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
      throw new AggregateError(errors, 'The isolated lease fixtures must be restored')
  }
})
