import { apiGetJson, test, expect } from './fixtures'
import type { APIRequestContext } from '@playwright/test'
import { z } from 'zod'

import { isSeededScriptedModel } from './helpers/scripted-model'

const API =
  process.env.E2E_API_BASE_URL ?? `http://localhost:${process.env.E2E_BACKEND_PORT ?? '8001'}`
const EMAIL = process.env.E2E_USER_EMAIL ?? process.env.E2E_EMAIL ?? 'playwright-e2e@moldy.dev'
const PASSWORD =
  process.env.E2E_USER_PASSWORD ?? process.env.E2E_PASSWORD ?? 'correct horse battery staple 42'
const SLOW = { timeout: 45_000 }

const workflowRun = z.object({
  id: z.string(),
  status: z.string(),
  workflow_id: z.string(),
  started_from: z.string(),
  parent_conversation_id: z.string().nullable(),
})

const pendingApproval = z.object({
  conversation_id: z.string().nullable(),
  agent_id: z.string().nullable(),
  kind: z.string(),
  actions: z.array(z.object({ name: z.string(), args: z.unknown() })),
})

async function login(request: APIRequestContext): Promise<Record<string, string>> {
  const res = await request.post(`${API}/api/auth/login`, {
    data: { email: EMAIL, password: PASSWORD },
  })
  expect(res.ok()).toBeTruthy()
  return { 'X-CSRF-Token': (await res.json()).csrf_token as string }
}

async function post<T>(
  request: APIRequestContext,
  csrf: Record<string, string>,
  url: string,
  data: unknown,
  method: 'post' | 'put' = 'post',
): Promise<T> {
  const res = await request[method](`${API}${url}`, { headers: csrf, data })
  expect(
    res.ok(),
    `${method.toUpperCase()} ${url} → ${res.status()} ${await res.text()}`,
  ).toBeTruthy()
  return (await res.json()) as T
}

const ref = (node: string, path: string) => ({ ref: { node, path } })
const text = (value: string) => ({ text: value })

function inquiryWorkflow(agentId: string) {
  return {
    schema_version: 'moldy.workflow.v1',
    inputs: [{ name: 'inquiry', type: 'string', required: true, label: '문의 내용' }],
    nodes: [
      { id: 'start', type: 'start' },
      {
        id: 'classify',
        type: 'agent',
        label: '문의 분류',
        agent_id: agentId,
        prompt: [text('분류: '), ref('input', '/inquiry')],
        output_schema: {
          type: 'object',
          properties: { urgent: { type: 'boolean' }, summary: { type: 'string' } },
          required: ['urgent', 'summary'],
        },
      },
      {
        id: 'is_urgent',
        type: 'decision_bool',
        label: '긴급한가',
        condition: { all: [{ source: 'classify', path: '/urgent', op: 'eq', value: true }] },
      },
      {
        id: 'review',
        type: 'approval',
        label: '담당자 승인',
        title: [text('긴급 문의: '), ref('classify', '/summary')],
        timeout_minutes: 60,
      },
      {
        id: 'done',
        type: 'output',
        label: '출력',
        fields: { summary: [ref('classify', '/summary')] },
      },
      { id: 'stop', type: 'fail', label: '거절 종료', reason: '거절했습니다' },
    ],
    edges: [
      { from: 'start', to: 'classify' },
      { from: 'classify', to: 'is_urgent' },
      { from: 'is_urgent', to: 'review', when: 'true' },
      { from: 'is_urgent', to: 'done', when: 'false' },
      { from: 'review', to: 'done', when: 'approved' },
      { from: 'review', to: 'stop', when: 'rejected' },
    ],
  }
}

test.describe('workflow as a chat tool', () => {
  test.skip(process.env.PW_SKIP_BACKEND === '1', 'Requires the FastAPI backend')
  test.setTimeout(180_000)

  let chatAgentId = ''
  let workflowId = ''

  test.beforeAll(async ({ request }) => {
    const csrf = await login(request)
    const models = (await (await request.get(`${API}/api/models`)).json()) as unknown[]
    const scripted = models.find(isSeededScriptedModel)
    if (!scripted) throw new Error('the seeded scripted model should exist')
    const agent = (name: string) =>
      post<{ id: string }>(request, csrf, '/api/agents', {
        name,
        system_prompt: '고객 문의를 처리합니다.',
        model_id: scripted.id,
      })
    const classifier = await agent('문의 분류 도우미')
    const chat = await agent('고객 상담 도우미')
    chatAgentId = chat.id
    const created = await post<{ id: string; draft_revision: number }>(
      request,
      csrf,
      '/api/workflows',
      { name: '고객 문의 처리' },
    )
    workflowId = created.id
    const saved = await post<{ draft_revision: number }>(
      request,
      csrf,
      `/api/workflows/${workflowId}/draft`,
      { revision: created.draft_revision, definition: inquiryWorkflow(classifier.id) },
      'put',
    )
    await post(request, csrf, `/api/workflows/${workflowId}/publish`, {
      revision: saved.draft_revision,
    })
  })

  test('the agent calls the workflow, its approval is decided in the chat, the chat resumes', async ({
    page,
    request,
  }) => {
    await page.goto(`/agents/${chatAgentId}/settings`)
    const panel = page.getByRole('region', { name: '채팅에서 부를 워크플로' })
    await panel.getByLabel('붙일 워크플로').selectOption(workflowId)
    await panel.getByRole('button', { name: '붙이기' }).click()
    await expect(panel.getByRole('list', { name: '붙인 워크플로' })).toContainText(
      '고객 문의 처리',
      SLOW,
    )

    const csrf = await login(request)
    const conversation = await post<{ id: string }>(
      request,
      csrf,
      `/api/agents/${chatAgentId}/conversations`,
      { title: '중복 결제 문의' },
    )
    await page.goto(`/agents/${chatAgentId}/conversations/${conversation.id}`)
    const composer = page.locator('textarea[data-moldy-composer-input="true"]').last()
    await expect(composer).toBeVisible(SLOW)
    const inquiry = 'E2E_CALL_WORKFLOW E2E_WORKFLOW_YES 결제가 두 번 됐어요'
    await composer.fill(inquiry)
    await composer.press('Enter')

    const listRuns = async () =>
      z
        .array(workflowRun)
        .parse(await apiGetJson(request, API + '/api/workflows/' + workflowId + '/runs'))
    const proposal = page.getByTestId('approval-approve-button')
    await expect(proposal).toBeEnabled(SLOW)
    const pending = z
      .object({ items: z.array(pendingApproval) })
      .parse(await apiGetJson(request, API + '/api/approvals?status=pending'))
    expect(pending.items.filter((row) => row.conversation_id === conversation.id)).toMatchObject([
      {
        agent_id: chatAgentId,
        kind: 'tool',
        actions: [
          { name: 'workflow_' + workflowId.replaceAll('-', '').slice(0, 12), args: { inquiry } },
        ],
      },
    ])
    expect(await listRuns()).toEqual([])
    await proposal.click()

    const card = page.getByRole('region', { name: /^워크플로 고객 문의 처리/ })
    await expect(card).toContainText('승인 대기', SLOW)
    const waiting = await listRuns()
    expect(waiting).toMatchObject([
      {
        workflow_id: workflowId,
        parent_conversation_id: conversation.id,
        status: 'waiting',
        started_from: 'chat_tool',
      },
    ])
    await card.getByRole('button', { name: '승인 후 계속' }).click()
    await expect(card).toContainText('완료', SLOW)

    await expect(
      page.locator('[data-moldy-message-id]').filter({ hasText: '워크플로 결과를 받았어요' }),
    ).toBeVisible(SLOW)
    expect(await listRuns()).toMatchObject([
      { ...waiting[0], status: 'completed', parent_conversation_id: conversation.id },
    ])
  })
})
