import { execFileSync } from 'node:child_process'
import { randomUUID } from 'node:crypto'
import path from 'node:path'
import type { Page } from '@playwright/test'
import { z } from 'zod'

import { API_BASE, apiGetJson, expect, loginApi, test } from './fixtures'
import { ready, requireScriptedStack, send } from './helpers/gateway-basics'
import { readOwnedChatMessages } from './helpers/chat-history-evidence'

function fixture(
  tenant: string,
  keyId: string,
  action: 'block' | 'configure' | 'enabled' | 'unset',
) {
  const backend = process.env.MOLDY_BACKEND_SOURCE_ROOT ?? path.resolve('../backend')
  return execFileSync(
    process.env.MOLDY_GATE_PYTHON ?? path.join(backend, '.venv/bin/python'),
    [path.join(backend, 'scripts/e2e_gateway_company.py'), action, tenant, keyId],
    { encoding: 'utf8' },
  ).trim()
}

async function startBuilder(page: Page, prompt: string) {
  await page.goto('/skills/builder')
  await page.getByRole('button', { name: '대화로 만들기', exact: true }).click()
  const dialog = page.getByRole('dialog')
  await dialog.getByLabel('요청').fill(prompt)
  const [response] = await Promise.all([
    page.waitForResponse(
      (r) => r.request().method() === 'POST' && r.url() === API_BASE + '/api/skill-builder',
    ),
    dialog.getByRole('button', { name: '대화 시작' }).click(),
  ])
  return response
}

test('플랫폼 모델을 금지한 회사는 설정 안내를 받고 회사 모델 지정 후 스킬 빌더를 이어 쓴다', async ({
  page,
  request,
}) => {
  test.setTimeout(180_000)
  requireScriptedStack()
  await loginApi(request)
  const active = z
    .array(z.object({ tenant_id: z.string().uuid(), is_active: z.boolean() }))
    .parse(await apiGetJson(request, API_BASE + '/api/me/organizations'))
    .find((org) => org.is_active)
  if (!active) throw new Error('Missing active E2E organization')
  const tenant = active.tenant_id
  const url = API_BASE + '/api/tenants/' + tenant + '/llm-settings'
  const catalog = async () => {
    const settings = z
      .object({
        allow_system_models: z.boolean(),
        items: z.array(
          z.object({
            role: z.string(),
            inherits: z.boolean(),
            configured: z.boolean(),
            provider: z.string().nullable(),
            model_name: z.string().nullable(),
          }),
        ),
      })
      .parse(await apiGetJson(request, url))
    return {
      allowed: settings.allow_system_models,
      primary: settings.items.find((row) => row.role === 'text_primary'),
    }
  }
  const initial = await catalog()
  expect(initial).toMatchObject({
    allowed: true,
    primary: { configured: true, inherits: true, provider: 'e2e_scripted' },
  })
  const prompt = '회의록을 정리하는 스킬을 만들어 주세요.'
  const key = randomUUID()
  const previous = z.enum(['unset', 'enabled']).parse(fixture(tenant, key, 'block'))
  try {
    expect(await catalog()).toMatchObject({
      allowed: false,
      primary: { configured: false, inherits: true, model_name: null },
    })
    const blocked = await startBuilder(page, prompt)
    expect(blocked.status()).toBe(409)
    expect(await blocked.json()).toMatchObject({ error: { code: 'SYSTEM_LLM_NOT_CONFIGURED' } })
    await expect(
      page.getByText(
        '스킬 빌더를 사용하려면 회사 관리자가 서비스 LLM에서 기본 텍스트 모델을 설정해야 합니다.',
      ),
    ).toBeVisible()
    await expect(page).toHaveURL(/\/skills\/builder$/)

    fixture(tenant, key, 'configure')
    expect(await catalog()).toMatchObject({
      allowed: false,
      primary: {
        configured: true,
        inherits: false,
        provider: 'e2e_scripted',
        model_name: 'gateway-company-scripted',
      },
    })
    await page.goto('/settings/company/models')
    await page.getByRole('tab', { name: '서비스 LLM', exact: true }).click()
    await expect(
      page.getByText(/회사 값: 회사 전용 가상 모델 .*gateway-company-scripted/),
    ).toBeVisible(ready)
    const created = await startBuilder(page, prompt)
    expect(created.ok()).toBe(true)
    const session = z
      .object({ id: z.string().uuid(), conversation_id: z.string().uuid() })
      .parse(await created.json())
    await expect(page).toHaveURL(new RegExp('/skills/builder/' + session.id), ready)
    await expect(page.getByText('E2E scripted document model is ready.').last()).toBeVisible(ready)
    await page.reload()
    await expect(page.getByTestId('skill-builder-rail')).toBeVisible(ready)
    await expect(
      page.locator('[data-moldy-message-role="user"]').filter({ hasText: prompt }),
    ).toBeVisible(ready)
    await send(page, session.conversation_id, 'E2E_TOKEN_USAGE_STREAM')
    const followUp = 'E2E token usage isolated conversation response.'
    await expect(page.getByText(followUp).last()).toBeVisible(ready)
    await expect
      .poll(() => readOwnedChatMessages(request, session.conversation_id), ready)
      .toContainEqual(expect.objectContaining({ role: 'assistant', content: followUp }))
    await page.reload()
    await expect(page.getByText(followUp).last()).toBeVisible(ready)
  } finally {
    fixture(tenant, key, previous)
    expect(await catalog()).toEqual(initial)
  }
})
