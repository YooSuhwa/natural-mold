import { type APIRequestContext, type Page } from '@playwright/test'
import { z } from 'zod'

import {
  API_BASE,
  apiGetJson,
  apiJson,
  apiPostJson,
  expect as playwrightExpect,
  loginApi,
  test as base,
} from '../fixtures'
import { registerOrgMember } from './member-session'
import { startUsageModel } from './gateway-usage-model'

export const expect = playwrightExpect.configure({ timeout: 30_000 })

const money = z
  .union([z.number(), z.string().min(1)])
  .transform(Number)
  .pipe(z.number().nonnegative())
const resource = z.object({ id: z.uuid() })
const budget = z.object({
  is_blocked: z.boolean(),
  available_amount: money.nullable(),
  periods: z.array(
    z.object({
      period: z.string(),
      limit: money,
      held: money,
      used: money,
      remaining: money,
    }),
  ),
  month_totals: z.object({
    request_count: z.number(),
    total_tokens: z.number(),
    cost_usd: money,
  }),
})

async function createMember(
  page: Page,
  request: APIRequestContext,
  model: Awaited<ReturnType<typeof startUsageModel>>,
) {
  const admin = await loginApi(request)
  const member = await registerOrgMember(page, request, admin)
  const csrf = { 'X-CSRF-Token': member.csrf_token }
  const org = z
    .array(resource.extend({ is_active: z.boolean(), tenant_id: z.uuid() }))
    .parse(await apiGetJson(request, API_BASE + '/api/me/organizations'))
    .find((o) => o.is_active)
  if (!org) throw new Error('검증용 조직이 없습니다.')
  const post = (path: string, data: Record<string, unknown>) =>
    apiPostJson(page.request, API_BASE + path, csrf, data)
  await post('/api/me/active-org', { org_id: org.id })
  const displayName = '문서 검토 ' + model.name.slice(-8)
  const modelId = resource.parse(
    await apiPostJson(request, API_BASE + '/api/models', admin, {
      provider: 'openai_compatible',
      model_name: model.name,
      display_name: displayName,
      base_url: model.baseURL,
      source: 'manual',
      supports_function_calling: true,
      context_window: 128000,
      max_output_tokens: 128,
      cost_per_input_token: 0,
      cost_per_output_token: 0.01,
      is_visible: true,
    }),
  ).id
  const credentialId = resource.parse(
    await post('/api/credentials', {
      name: displayName,
      definition_key: 'openai_compatible',
      data: { api_key: model.apiKey, base_url: model.baseURL },
    }),
  ).id
  const limitURL =
    API_BASE +
    '/api/usage-limits?' +
    new URLSearchParams({
      scope: 'user',
      id: member.user.id,
      org_id: org.id,
    })
  async function setMonth(limit: string) {
    const saved = await request.get(limitURL)
    expect(saved.ok()).toBe(true)
    const result = await request.put(limitURL, {
      headers: { ...admin, 'If-Match': saved.headers().etag },
      data: { monthly_spend_limit: limit },
    })
    expect(result.status(), await result.text()).toBe(200)
  }
  async function readBudget(context: APIRequestContext = page.request) {
    return budget.parse(await apiGetJson(context, API_BASE + '/api/me/usage-limits'))
  }
  async function createAgent() {
    const agent = resource.parse(
      await post('/api/agents', {
        name: displayName,
        system_prompt: '요청받은 내용을 한 문장으로 답해 주세요.',
        model_id: modelId,
        model_params: { max_tokens: 128 },
        runtime_policy: { version: 1 },
      }),
    )
    await apiJson(
      await page.request.patch(API_BASE + '/api/agents/' + agent.id + '/memory-settings', {
        headers: csrf,
        data: { memory_policy_override: 'off' },
      }),
      '기억 사용 설정',
    )
    return agent.id
  }
  async function chat() {
    const agentId = await createAgent()
    const conversation = resource.parse(
      await post('/api/agents/' + agentId + '/conversations', {
        title: '검토 결과 확인',
      }),
    )
    return {
      agentId,
      id: conversation.id,
      path: '/agents/' + agentId + '/conversations/' + conversation.id,
    }
  }
  return {
    model,
    modelId,
    credentialId,
    displayName,
    org,
    admin,
    csrf,
    post,
    createAgent,
    chat,
    readBudget,
    setMonth,
  }
}

export const test = base.extend<{ member: Awaited<ReturnType<typeof createMember>> }>({
  member: async ({ page, request }, provide) => {
    if (!process.env.MOLDY_TEST_RUN_ROOT || process.env.E2E_LANE !== 'scripted') {
      throw new Error('격리 E2E에서만 가상 모델을 등록할 수 있습니다.')
    }
    const model = await startUsageModel()
    try {
      await provide(await createMember(page, request, model))
    } finally {
      await model.close()
    }
  },
})

export const memberOptions = {
  storageState: { cookies: [], origins: [] },
  timezoneId: 'Asia/Seoul',
  locale: 'ko-KR',
}
