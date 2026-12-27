import { randomUUID } from 'node:crypto'
import type { APIRequestContext, Locator, Page } from '@playwright/test'
import { z } from 'zod'
import {
  API_BASE,
  apiDeleteOk,
  apiGetJson,
  apiPostJson,
  expect,
  loginApi,
  test as base,
} from '../fixtures'
import { sendMessageForRun, waitForRunStatus } from '../langgraph-v3-helpers'
import { purgeAgent } from './agent-purge'
import { gatewayModelServer } from './gateway-model-server'

const resource = z.object({ id: z.uuid() })
const organization = resource.extend({
  tenant_id: z.uuid(),
  name: z.string(),
  is_active: z.boolean(),
  roles: z.array(z.string()),
})

export const modelRecord = resource.extend({
  model_name: z.string(),
  display_name: z.string(),
  version: z.string(),
})

type Cleanup = () => Promise<void>

async function catalog(page: Page, request: APIRequestContext, cleanup: Cleanup[]) {
  const headers = await loginApi(request)
  const get = (path: string) => apiGetJson(request, API_BASE + path)
  const post = (path: string, data: Record<string, unknown>) =>
    apiPostJson(request, API_BASE + path, headers, data)
  const active = z
    .array(organization)
    .parse(await get('/api/me/organizations'))
    .find((org) => org.is_active)
  if (!active || !active.roles.includes('admin')) throw new Error('관리자 조직이 필요합니다.')
  const orgId = active.id
  const tenant = '/api/tenants/' + active.tenant_id
  const models = tenant + '/models'
  const suffix = randomUUID().slice(0, 8)

  function trackModel(path: string, id: string) {
    const url = API_BASE + path + '/' + id
    cleanup.push(async () => {
      await expect
        .poll(async () => (await request.delete(url, { headers })).status(), {
          message:
            '에이전트 삭제가 완료되면 연결된 테스트 모델도 제거해야 합니다. ' + path + '/' + id,
          timeout: 30_000,
        })
        .toBe(204)
    })
  }

  async function connection(label: string, fixedReply?: string) {
    const server = await gatewayModelServer(label, fixedReply)
    cleanup.push(server.close)
    const name = label + ' ' + suffix
    const path = tenant + '/credentials'
    const key = resource.parse(
      await post(path, {
        definition_key: 'openai_compatible',
        name,
        allowed_org_ids: [orgId],
        data: { base_url: server.baseUrl, api_key: server.apiKey },
      }),
    )
    cleanup.push(() => apiDeleteOk(request, API_BASE + path + '/' + key.id, headers))
    return { name, id: key.id, baseUrl: server.baseUrl, fail: server.fail, reply: server.reply }
  }

  async function model(
    slug: string,
    label: string,
    options: Record<string, unknown> = {},
    path = models,
  ) {
    const data = await post(path, {
      provider: 'openai_compatible',
      model_name: slug + '-' + suffix,
      display_name: label + ' ' + suffix,
      context_window: 128000,
      supports_function_calling: true,
      source: 'manual',
      cost_per_input_token: 0.000002,
      cost_per_output_token: 0.000004,
      ...(path === models ? { allowed_org_ids: [orgId] } : {}),
      ...options,
    })
    const item = modelRecord.parse(data)
    trackModel(path, item.id)
    return item
  }

  async function agent(modelId: string) {
    const name = '회의 기록 도우미 ' + suffix
    const agent = resource.parse(
      await post('/api/agents', {
        name,
        system_prompt: '회의 안건을 한국어 한 문장으로 정리하세요.',
        model_id: modelId,
        runtime_policy: { version: 1 },
      }),
    )
    cleanup.push(() => purgeAgent(request, headers, agent.id))
    return { ...agent, name }
  }

  async function chat(
    agentId: string,
    question: string,
    answer: string,
    model: string,
    conversationId?: string,
  ) {
    const id =
      conversationId ??
      resource.parse(
        await post('/api/agents/' + agentId + '/conversations', {
          title: '회의 안건 ' + suffix,
        }),
      ).id
    await page.goto('/agents/' + agentId + '/conversations/' + id)
    const run = await sendMessageForRun(page, id, question)
    const prefix = '/api/conversations/' + id
    await waitForRunStatus(request, id, run, 'completed', 60_000)
    expect(await get(prefix + '/runs/' + run)).toMatchObject({ id: run, model_name: model })
    const bubble = page.locator('[data-moldy-message-role="assistant"]').filter({ hasText: answer })
    const summary = page.getByTestId('run-summary')
    const show = async () => {
      await expect(bubble).toBeVisible({ timeout: 30_000 })
      await expect(summary).toHaveAttribute('data-run-id', run)
      await expect(summary.getByText('사용한 모델 ' + model, { exact: true })).toBeVisible()
    }
    await show()
    await page.reload()
    await show()
    const saved = z
      .object({
        messages: z.array(z.object({ role: z.string(), content: z.string() })),
      })
      .parse(await get(prefix + '/messages'))
    expect(saved.messages.filter((message) => message.role === 'user')).toEqual([
      { role: 'user', content: question },
    ])
    expect(
      saved.messages
        .filter((message) => message.role === 'assistant')
        .map((message) => message.content),
    ).toEqual([answer])
    return run
  }

  return {
    tenant,
    models,
    active,
    suffix,
    connection,
    get,
    post,
    headers,
    model,
    agent,
    chat,
    trackModel,
  }
}

export async function company(page: Page, tab = '모델') {
  await page.goto('/settings/company/models')
  const target = page.getByRole('tab', { name: tab, exact: true })
  if (tab !== '모델') await target.click()
  await expect(target).toHaveAttribute('aria-selected', 'true')
}

export async function submit(button: Locator, method: string, path: string, status = 200) {
  const [response] = await Promise.all([
    button
      .page()
      .waitForResponse(
        (response) =>
          response.request().method() === method && new URL(response.url()).pathname === path,
      ),
    button.click(),
  ])
  expect(response.status(), method + ' ' + path).toBe(status)
  if (method === 'PUT' || method === 'PATCH' || path.endsWith('/reset')) {
    expect(await response.request().headerValue('if-match')).toBeTruthy()
  }
  return response
}

export type Gateway = Awaited<ReturnType<typeof catalog>>

export const test = base.extend<{ gateway: Gateway }>({
  gateway: async ({ request, page }, use) => {
    const cleanup: Cleanup[] = []
    try {
      await use(await catalog(page, request, cleanup))
    } finally {
      const errors: unknown[] = []
      for (const remove of cleanup.reverse()) {
        try {
          await remove()
        } catch (error) {
          errors.push(error)
        }
      }
      if (errors.length === 1) throw errors[0]
      if (errors.length) throw new AggregateError(errors, '모델 테스트 정리에 실패했습니다.')
    }
  },
})
