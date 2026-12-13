import { API_BASE, expect, loginApi, test } from './fixtures'
import { scriptedModelId, SEEDED_SCRIPTED_MODEL_NAME } from './helpers/scripted-model'
import { records } from './langgraph-v3-helpers'

test('the model catalog labels usage in the active company', async ({ page, request }) => {
  const headers = await loginApi(request)
  const id = await scriptedModelId(request)
  const count = async (hidden: boolean) => {
    const response = await request.get(API_BASE + '/api/models?include_hidden=' + hidden)
    expect(response.status()).toBe(200)
    const model = records(await response.json(), 'catalog').find((m) => m.id === id)
    expect(model?.agent_count_scope).toBe('company')
    expect(typeof model?.agent_count).toBe('number')
    return Number(model?.agent_count)
  }
  const initial = await count(false)
  const created = await request.post(API_BASE + '/api/agents', {
    headers,
    data: { name: '회사별 사용량 검증', model_id: id, system_prompt: 'Catalog usage fixture.' },
  })
  expect(created.status()).toBe(201)
  try {
    expect(await count(true)).toBe(initial + 1)
    await page.goto('/settings/models')
    await expect(
      page.getByRole('button', { name: '현재 회사의 에이전트 수', exact: true }),
    ).toBeVisible()
    const row = page.getByRole('row').filter({ hasText: SEEDED_SCRIPTED_MODEL_NAME })
    await expect(row.getByText(String(initial + 1), { exact: true })).toBeVisible()
  } finally {
    const removed = await request.delete(API_BASE + '/api/agents/' + (await created.json()).id, {
      headers,
    })
    expect(removed.ok()).toBe(true)
  }
})
