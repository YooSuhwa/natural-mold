import type { APIRequestContext, APIResponse, Page } from '@playwright/test'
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
  type CsrfHeaders,
} from './fixtures'
import { companyPolicyUrl, usePublishedWebProtection } from './helpers/company-guardrails'
import { readOwnedChatMessages } from './helpers/chat-history-evidence'
import { scriptedModelId } from './helpers/scripted-model'

const contact = 'meeting-team@example.invalid'
const prefix = '주간 회의 안건, 진행 현황, 다음 일정. '.repeat(32) + '문의 '
const longMessage = prefix + contact
const admitted = prefix + '[이메일]'
const slow = { timeout: 60_000 }
const id = z.object({ id: z.string() })
const draft = id.extend({ draft_revision: z.number() })
const policy = z.object({ configured: z.record(z.string(), z.unknown()) })

async function onDetection(
  request: APIRequestContext,
  headers: CsrfHeaders,
  mode: 'block' | 'redact',
) {
  const url = (await companyPolicyUrl(request)) + '/conversation-gate'
  const current = await request.get(url)
  const { configured } = policy.parse(await apiJson(current, 'read input protection'))
  const saved = await request.put(url, {
    headers: { ...headers, 'If-Match': current.headers().etag },
    data: { ...configured, on_detection: mode },
  })
  expect(await apiJson(saved, 'set input protection')).toMatchObject({
    configured: { web_mode: 'enforce', prohibit_original: true, on_detection: mode },
    effective: { web_ingress: 'enforce', agent_api: 'enforce', other_web: 'enforce' },
  })
}

async function expectBlocked(response: Pick<APIResponse, 'status' | 'json'>) {
  expect(response.status()).toBe(422)
  const result: unknown = await response.json()
  expect(result).toMatchObject({ error: { code: 'guardrail_blocked' } })
  expect(JSON.stringify(result)).not.toContain(contact)
}

async function createAgent(request: APIRequestContext, csrf: CsrfHeaders, name: string) {
  const agent = await apiPostJson(request, API_BASE + '/api/agents', csrf, {
    name,
    system_prompt: '회의 안건을 검토합니다.',
    model_id: await scriptedModelId(request),
    identity_mode: 'fixed',
  })
  return id.parse(agent).id
}

async function publishWorkflow(request: APIRequestContext, csrf: CsrfHeaders, agentId: string) {
  const workflows = API_BASE + '/api/workflows'
  const created = draft.parse(
    await apiPostJson(request, workflows, csrf, { name: '회의 안건 검토 ' + Date.now() }),
  )
  const path = workflows + '/' + created.id
  const topic = { ref: { node: 'input', path: '/topic' } }
  const definition = {
    schema_version: 'moldy.workflow.v1',
    inputs: [{ name: 'topic', type: 'string', required: true, label: '회의 안건' }],
    nodes: [
      { id: 'start', type: 'start' },
      {
        id: 'review',
        type: 'agent',
        label: '안건 검토',
        agent_id: agentId,
        prompt: [topic],
        output_schema: {
          type: 'object',
          properties: { urgent: { type: 'boolean' } },
          required: ['urgent'],
        },
      },
      {
        id: 'done',
        type: 'output',
        fields: { topic: [topic], urgent: [{ ref: { node: 'review', path: '/urgent' } }] },
      },
    ],
    edges: [
      { from: 'start', to: 'review' },
      { from: 'review', to: 'done' },
    ],
  }
  const saved = await request.put(path + '/draft', {
    headers: csrf,
    data: { revision: created.draft_revision, definition },
  })
  const { draft_revision } = draft.parse(await apiJson(saved, 'save workflow'))
  await apiPostJson(request, path + '/publish', csrf, { revision: draft_revision })
  return created.id
}

function submitWorkflow(page: Page, workflowId: string) {
  return Promise.all([
    page.waitForResponse(
      (response) =>
        response.request().method() === 'POST' &&
        new URL(response.url()).pathname === '/api/workflows/' + workflowId + '/runs',
      slow,
    ),
    page.getByRole('dialog').getByRole('button', { name: '실행', exact: true }).click(),
  ]).then(([response]) => response)
}

test.describe('입력 전체 검사와 실행 기록', () => {
  test.setTimeout(180_000)
  usePublishedWebProtection()

  test('공개 API가 본문 끝과 중첩된 메타데이터를 검사하고 가린 대화와 응답을 유지한다', async ({
    page,
    request,
    playwright,
  }) => {
    const csrf = await loginApi(request)
    const agentName = '회의 접수 도우미 ' + Date.now()
    const agentId = await createAgent(request, csrf, agentName)
    await page.goto('/settings/agent-api')
    const candidate = page.locator('.moldy-card').filter({ hasText: agentName })
    const [deployment] = await Promise.all([
      page.waitForResponse(
        (response) =>
          response.request().method() === 'POST' &&
          new URL(response.url()).pathname === '/api/agent-api/deployments',
        slow,
      ),
      candidate.getByRole('button', { name: '배포', exact: true }).click(),
    ])
    const deployed = id
      .extend({ public_id: z.string(), agent_id: z.string() })
      .parse(await apiJson(deployment, 'deploy agent'))
    expect(deployed.agent_id).toBe(agentId)
    await expect(candidate.getByText('배포됨')).toBeVisible(slow)
    const keys = API_BASE + '/api/agent-api/keys'
    const issued = id.extend({ key: z.string() }).parse(
      await apiPostJson(request, keys, csrf, {
        name: '회의 접수용 일회성 호출 ' + Date.now(),
        deployment_ids: [deployed.id],
        scopes: ['invoke'],
        expires_in_days: 1,
      }),
    )
    const external = await playwright.request.newContext({
      baseURL: API_BASE,
      storageState: { cookies: [], origins: [] },
      extraHTTPHeaders: { Authorization: 'Bearer ' + issued.key },
    })
    try {
      const agent = { agent_id: deployed.public_id }
      const thread = id
        .extend({ conversation_id: z.string() })
        .parse(
          await apiJson(await external.post('/v1/threads', { data: agent }), 'create API thread'),
        )
      const run = (content: string, note: string) =>
        external.post('/v1/threads/' + thread.id + '/runs/wait', {
          data: {
            ...agent,
            input: { messages: [{ role: 'user', content }] },
            metadata: { nested: { note } },
          },
          timeout: slow.timeout,
        })
      const marker = ' E2E_ROOM_HANDOFF_SAMPLE 4'
      await onDetection(request, csrf, 'block')
      await expectBlocked(await run(longMessage + marker, '회의 안건'))
      await expectBlocked(await run('회의 안건', longMessage))
      await expect(readOwnedChatMessages(request, thread.conversation_id)).resolves.toEqual([])
      await onDetection(request, csrf, 'redact')
      const submitted = await apiJson(
        await run(longMessage + marker, '회의 안건'),
        'submit checked API request',
      )
      expect(submitted).toMatchObject({
        ...agent,
        thread_id: thread.id,
        status: 'succeeded',
        output: { answer: 'Evidence item 4.' },
      })
      await page.reload()
      await expect(candidate.getByText('배포됨')).toBeVisible(slow)
      await expect(candidate.getByText(deployed.public_id, { exact: true })).toBeVisible(slow)
      const result = await apiGetJson(external, '/v1/runs/' + id.parse(submitted).id)
      expect(result).toEqual(submitted)
      expect(JSON.stringify(result)).not.toContain(contact)
      const history = await readOwnedChatMessages(request, thread.conversation_id)
      expect(history).toContainEqual(
        expect.objectContaining({ role: 'user', content: admitted + marker }),
      )
      expect(history).toContainEqual(
        expect.objectContaining({ role: 'assistant', content: 'Evidence item 4.' }),
      )
      expect(JSON.stringify(history)).not.toContain(contact)
      const uiView = await request.get(API_BASE + '/api/conversations/' + thread.conversation_id)
      expect(uiView.status()).toBe(404)
    } finally {
      await external.dispose()
      const revoked = await apiPostJson(request, keys + '/' + issued.id + '/revoke', csrf)
      expect(revoked).toMatchObject({ id: issued.id, revoked_at: expect.any(String) })
    }
  })

  test('수동 실행과 웹훅에서 차단된 긴 안건을 가려 재실행하고 저장된 입출력을 다시 연다', async ({
    page,
    request,
    playwright,
  }) => {
    const csrf = await loginApi(request)
    const agentId = await createAgent(request, csrf, '회의 안건 검토 도우미 ' + Date.now())
    const workflowId = await publishWorkflow(request, csrf, agentId)
    const path = '/workflows/' + workflowId
    const api = API_BASE + '/api' + path
    const hook = id
      .extend({ public_id: z.string(), token: z.string() })
      .parse(await apiPostJson(request, api + '/webhooks', csrf, { name: '안건 접수' }))
    const delivery = await playwright.request.newContext({
      baseURL: API_BASE,
      storageState: { cookies: [], origins: [] },
      extraHTTPHeaders: { Authorization: 'Bearer ' + hook.token },
    })
    const endpoint = '/hooks/workflows/' + hook.public_id + '/runs'
    const marker = ' E2E_WORKFLOW_YES'
    const input = { topic: longMessage + marker }
    const checked = { topic: admitted + marker }
    const output = { ...checked, urgent: true }
    const fromHook = () => delivery.post(endpoint, { data: { inputs: input } })
    const detail = (runId: string) => apiGetJson(request, API_BASE + '/api/workflow-runs/' + runId)
    const assertPage = async () => {
      for (const [heading, data] of [
        ['입력', checked],
        ['최종 출력', output],
      ] as const) {
        const section = page
          .locator('section')
          .filter({ has: page.getByRole('heading', { name: heading, exact: true }) })
        const block = section.locator('h2 + pre')
        await expect(block).toBeVisible(slow)
        expect(JSON.parse(await block.innerText())).toEqual(data)
      }
      await expect(page.getByText(contact)).toHaveCount(0)
    }
    try {
      await onDetection(request, csrf, 'block')
      await page.goto(path)
      await page.getByRole('button', { name: '시험 실행' }).click()
      const field = page.getByRole('dialog').getByLabel(/회의 안건/)
      await field.fill(input.topic)
      await expectBlocked(await submitWorkflow(page, workflowId))
      await expect(page.getByText('가드레일 정책에 따라 실행을 멈췄습니다.')).toBeVisible(slow)
      await expect(field).toHaveValue(input.topic)
      await expectBlocked(await fromHook())
      expect(await apiGetJson(request, api + '/runs')).toEqual([])

      await onDetection(request, csrf, 'redact')
      const response = await submitWorkflow(page, workflowId)
      expect(response.status()).toBe(201)
      const manual = id.parse(await response.json())
      await expect(page).toHaveURL(path + '/runs/' + manual.id, slow)
      await assertPage()
      await page.reload()
      await assertPage()
      const saved = await detail(manual.id)
      expect(saved).toMatchObject({
        status: 'completed',
        started_from: 'manual',
        input: checked,
        output,
      })
      expect(JSON.stringify(saved)).not.toContain(contact)

      const delivered = await fromHook()
      expect(delivered.status()).toBe(202)
      const { run_id } = z.object({ run_id: z.string() }).parse(await delivered.json())
      const resultUrl = endpoint + '/' + run_id
      await expect
        .poll(() => apiGetJson(delivery, resultUrl), slow)
        .toMatchObject({ status: 'completed', output })
      const second = await detail(run_id)
      expect(second).toMatchObject({
        status: 'completed',
        started_from: 'webhook',
        input: checked,
        output,
      })
      expect(JSON.stringify(second)).not.toContain(contact)
      await page.goto(path + '/runs')
      await page
        .locator('a[href="' + path + '/runs/' + run_id + '"]')
        .getByText('웹훅')
        .click()
      await assertPage()
    } finally {
      await delivery.dispose()
      await apiDeleteOk(request, API_BASE + '/api/workflow-webhooks/' + hook.id, csrf)
    }
  })
})
