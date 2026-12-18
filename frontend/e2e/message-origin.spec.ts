import { randomUUID } from 'node:crypto'
import { z } from 'zod'
import { API_BASE, apiPostJson, expect, loginApi, test } from './fixtures'
import { scriptedModelId } from './helpers/scripted-model'

const resource = z.object({ id: z.uuid() })
test('a manual firing keeps its exact details and restores keyboard focus after reload', async ({
  page,
}) => {
  test.setTimeout(150_000)
  const request = page.request
  const csrf = await loginApi(request)
  const post = (path: string, data: Record<string, unknown>) =>
    apiPostJson(request, API_BASE + path, csrf, data)
  const suffix = randomUUID().slice(0, 8)
  const agent = resource.parse(
    await post('/api/agents', {
      name: '조사 담당 ' + suffix,
      model_id: await scriptedModelId(request),
      system_prompt: '짧게 요약하세요.',
      identity_mode: 'fixed',
    }),
  )
  const title = '이번 달 고객 인터뷰에서 확인한 기능별 개선 의견과 우선순위 ' + suffix
  const trigger = resource.parse(
    await post('/api/agents/' + agent.id + '/triggers', {
      name: title,
      trigger_type: 'interval',
      schedule_config: { interval_minutes: 120 },
      input_message: '고객 인터뷰를 요약해 주세요.',
    }),
  )
  const run = resource
    .extend({ conversation_id: z.uuid() })
    .parse(await post('/api/triggers/' + trigger.id + '/run-now', {}))
  await page.goto('/agents/' + agent.id + '/conversations/' + run.conversation_id)
  const details = page.getByRole('button', { name: title, exact: true })
  await expect(details).toHaveCount(1)
  await page.reload()
  await expect(details).toHaveCount(1)
  const loaded = page.waitForResponse(API_BASE + '/api/triggers/' + trigger.id + '/runs/' + run.id)
  await details.press('Enter')
  expect((await loaded).ok()).toBe(true)
  await expect(page.getByRole('dialog').getByText('완료', { exact: true })).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(details).toBeFocused()
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
})
