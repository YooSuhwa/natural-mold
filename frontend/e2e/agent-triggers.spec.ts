import ko from '../messages/ko.json'
import { test, expect } from './fixtures'
import type { APIRequestContext } from '@playwright/test'
import { scriptedModelId } from './helpers/scripted-model'

const API =
  process.env.E2E_API_BASE_URL ?? `http://localhost:${process.env.E2E_BACKEND_PORT ?? '8001'}`
const EMAIL = process.env.E2E_USER_EMAIL ?? process.env.E2E_EMAIL ?? 'playwright-e2e@moldy.dev'
const PASSWORD =
  process.env.E2E_USER_PASSWORD ?? process.env.E2E_PASSWORD ?? 'correct horse battery staple 42'

async function login(request: APIRequestContext): Promise<Record<string, string>> {
  const res = await request.post(`${API}/api/auth/login`, {
    data: { email: EMAIL, password: PASSWORD },
  })
  expect(res.ok()).toBeTruthy()
  return { 'X-CSRF-Token': (await res.json()).csrf_token as string }
}

test.describe('Agent schedule triggers', () => {
  test.skip(process.env.PW_SKIP_BACKEND === '1', 'Requires the FastAPI backend')

  let csrf: Record<string, string>
  let agentId: string
  const triggerName = `E2E Interval Trigger ${Date.now()}`

  test.beforeAll(async ({ request }) => {
    csrf = await login(request)
    const agent = (await (
      await request.post(`${API}/api/agents`, {
        headers: csrf,
        data: {
          name: '팀 소식 도우미',
          system_prompt: 'x',
          model_id: await scriptedModelId(request),
          identity_mode: 'fixed',
        },
      })
    ).json()) as { id: string }
    agentId = agent.id

    const res = await request.post(`${API}/api/agents/${agentId}/triggers`, {
      headers: csrf,
      data: {
        name: triggerName,
        trigger_type: 'interval',
        schedule_config: { interval_minutes: 30 },
        input_message: 'Run the scheduled task.',
      },
    })
    expect(res.status(), await res.text()).toBe(201)
  })

  test.afterAll(async ({ request }) => {
    if (agentId) await request.delete(`${API}/api/agents/${agentId}`, { headers: csrf })
  })

  test('a created interval trigger renders in the settings triggers tab', async ({ page }) => {
    await page.goto(`/agents/${agentId}/settings`)
    await page.getByRole('tab', { name: '예약 실행' }).click()

    await expect(page.getByText('매 30분').first()).toBeVisible()
  })

  test('a stop condition is saved, shown in the list and kept when the schedule is reopened', async ({
    page,
  }) => {
    const labels = ko.agent.schedule
    const condition = '부산 창고 재고가 100개 이상이 되면'
    await page.goto('/settings/schedules')
    const row = page.getByRole('row').filter({ hasText: triggerName })
    const edit = row.getByRole('button', { name: ko.scheduleCenter.actions.edit, exact: true })
    const editor = page.getByRole('dialog')
    const field = editor.getByRole('textbox', { name: labels.labels.stopCondition })

    await edit.click()
    await expect(field).toHaveValue('')
    await field.fill(condition)
    const save = editor.getByRole('button', { name: labels.update, exact: true })
    await expect(save).toBeEnabled({ timeout: 15_000 })
    await save.click()
    await expect(editor).toBeHidden({ timeout: 15_000 })
    await expect(row).toContainText(`멈출 조건: ${condition}`)

    await page.reload()
    await edit.click()
    await expect(field).toHaveValue(condition)
    await editor.getByRole('button', { name: labels.types.oneTime, exact: true }).click()
    await expect(field).toHaveCount(0)
    await editor.getByRole('button', { name: labels.cancel, exact: true }).click()
  })
})
