import { randomUUID } from 'node:crypto'
import type { APIRequestContext, Browser, Page } from '@playwright/test'
import { z } from 'zod'

import {
  API_BASE,
  apiDeleteOk,
  apiGetJson,
  apiPostJson,
  expect,
  type CsrfHeaders,
} from '../fixtures'
import { fixtureRunInput } from './ag-ui-run-receipt'
import { clickAndWait, requireScriptedInstallation, waitForApp } from './gateway-controls'
import { scriptedModelId } from './scripted-model'

const resource = z.object({ id: z.uuid() })
const setting = z.object({ key: z.string(), value: z.unknown(), stored: z.unknown() })
const review = z.object({
  entity: z.string(),
  audit_event_id: z.uuid(),
  updated_at: z.string(),
  correct: z.boolean().nullable(),
  count: z.number(),
})
export const gateReviewItems = z.object({ items: z.array(review) })
export const reviewVersion = (updatedAt: string) => '"' + updatedAt.replace(/Z$/, '+00:00') + '"'

export async function reviewPreference(request: APIRequestContext) {
  const data = await apiGetJson(request, API_BASE + '/api/me/settings')
  const settings = z.object({ settings: z.array(setting) }).parse(data).settings
  const preference = settings.find((item) => item.key === 'chat.gate_review')
  if (!preference) throw new Error('Missing chat review preference')
  return preference
}

type ReviewExercise = (company: string, agentId: string) => Promise<void>

async function activeOrganization(request: APIRequestContext) {
  const current = z
    .array(resource.extend({ tenant_id: z.uuid(), is_active: z.boolean() }))
    .parse(await apiGetJson(request, API_BASE + '/api/me/organizations'))
    .find((entry) => entry.is_active)
  if (!current) throw new Error('Missing active organization')
  return current
}

async function withAgent(
  request: APIRequestContext,
  headers: CsrfHeaders,
  company: string,
  exercise: ReviewExercise,
) {
  const agent = resource.parse(
    await apiPostJson(request, API_BASE + '/api/agents', headers, {
      name: '제품 회의 도우미',
      system_prompt: '회의 안건을 정리해 주세요.',
      model_id: await scriptedModelId(request),
    }),
  )
  try {
    await exercise(company, agent.id)
  } finally {
    await apiDeleteOk(request, API_BASE + '/api/agents/' + agent.id, headers)
  }
}

export async function withReviewCompany(
  request: APIRequestContext,
  headers: CsrfHeaders,
  exercise: ReviewExercise,
) {
  requireScriptedInstallation()
  const current = await activeOrganization(request)
  const company = '/api/tenants/' + current.tenant_id
  const gate = API_BASE + company + '/guardrails/conversation-gate'
  const state = z.object({ configured: z.record(z.string(), z.unknown()) })
  const { configured } = state.parse(await apiGetJson(request, gate))
  const preference = await reviewPreference(request)
  expect(preference.value).toBe(false)
  const publish = async (data: Record<string, unknown>) => {
    const latest = await request.get(gate)
    expect(latest.ok()).toBe(true)
    const result = await request.put(gate, {
      headers: { ...headers, 'If-Match': latest.headers().etag },
      data,
    })
    expect(result.status()).toBe(200)
    expect(state.parse(await result.json()).configured).toEqual(data)
  }
  try {
    await publish({
      web_mode: 'off',
      display_restriction: 'protected',
      on_detection: 'redact',
      prohibit_original: false,
      required_detector: 'common',
      output_hold: 'progressive',
      entity_actions: {},
    })
    await withAgent(request, headers, company, exercise)
  } finally {
    try {
      const reset = await request.patch(API_BASE + '/api/me/settings', {
        headers,
        data: { values: { 'chat.gate_review': preference.stored ?? null } },
      })
      expect(reset.ok()).toBe(true)
    } finally {
      await publish(configured)
    }
  }
}

export async function withNewCompany(
  request: APIRequestContext,
  headers: CsrfHeaders,
  exercise: ReviewExercise,
) {
  requireScriptedInstallation()
  const get = (path: string) => apiGetJson(request, API_BASE + path)
  const post = (path: string, data: Record<string, unknown>) =>
    apiPostJson(request, API_BASE + path, headers, data)
  const home = await activeOrganization(request)
  const user = resource.extend({ email: z.string() }).parse(await get('/api/auth/me'))
  const { tenant, invitation } = z
    .object({
      tenant: resource,
      invitation: z.object({ token: z.string() }),
    })
    .parse(
      await post('/api/admin/tenants', {
        name: '다온기획',
        slug: 'review-' + randomUUID().slice(0, 8),
        first_admin_email: user.email,
        first_organization_name: '운영팀',
        allow_system_models: true,
      }),
    )
  const company = '/api/tenants/' + tenant.id
  const switchTo = (org_id: string) => post('/api/me/active-org', { org_id })
  try {
    expect(await post('/api/invitations/accept', { token: invitation.token })).toMatchObject({
      tenant_id: tenant.id,
    })
    const { organization } = z.object({ organization: resource }).parse(
      await post(company + '/organizations', {
        name: '서비스기획팀',
        administrator: { user_id: user.id },
      }),
    )
    expect(await switchTo(organization.id)).toMatchObject({
      tenant_id: tenant.id,
      org_id: organization.id,
    })
    await withAgent(request, headers, company, exercise)
  } finally {
    expect(await switchTo(home.id)).toMatchObject({ org_id: home.id })
  }
}

export async function createReviewChat(
  request: APIRequestContext,
  headers: CsrfHeaders,
  agentId: string,
  title: string,
) {
  return resource.parse(
    await apiPostJson(request, API_BASE + '/api/agents/' + agentId + '/conversations', headers, {
      title,
    }),
  ).id
}

export async function preparePreviousReviews(
  request: APIRequestContext,
  headers: CsrfHeaders,
  agentId: string,
) {
  const revisions: Array<{
    path: string
    audit_event_id: string
    entity: string
    version: string
  }> = []
  const previous = 199
  const content = [
    '자료 정리용 가상 예시입니다.',
    '이름: 김서윤. 이메일: archive@example.invalid. 전화: 010-1234-5678.',
    '안내 페이지: https://archive.example.invalid/guide . 주소: 서울특별시 가람구 다온로 110.',
    '서버 주소: 192.0.2.33. 차량번호: 12가3456. 우편번호: 04524.',
  ].join('\n')
  while (revisions.length < previous) {
    const id = await createReviewChat(
      request,
      headers,
      agentId,
      '회의 자료 검토 ' + revisions.length,
    )
    const base = API_BASE + '/api/conversations/' + id
    const run = await request.post(base + '/ag-ui/runs', {
      headers,
      data: fixtureRunInput(id, content),
    })
    expect(run.status()).toBe(200)
    expect(await run.text()).toMatch(/"type"\s*:\s*"RUN_FINISHED"/)
    const path = base + '/gate-feedback'
    const { items } = gateReviewItems.parse(await apiGetJson(request, path))
    expect(items).toEqual(
      expect.arrayContaining([
        expect.objectContaining({ entity: 'EMAIL', correct: null }),
        expect.objectContaining({ entity: 'PHONE', correct: null }),
      ]),
    )
    for (const { audit_event_id, entity, updated_at } of items.slice(
      0,
      previous - revisions.length,
    )) {
      const saved = await request.post(path, {
        headers: { ...headers, 'If-Match': reviewVersion(updated_at) },
        data: { audit_event_id, entity, correct: true },
      })
      expect(saved.status()).toBe(204)
      revisions.push({ path, audit_event_id, entity, version: saved.headers().etag })
    }
  }
  return async function markFourIncorrect() {
    for (const { path, audit_event_id, entity, version } of revisions.slice(0, 4)) {
      const changed = await request.post(path, {
        headers: { ...headers, 'If-Match': version },
        data: { audit_event_id, entity, correct: false },
      })
      expect(changed.status()).toBe(204)
    }
  }
}

export async function checkSharedContacts(
  page: Page,
  browser: Browser,
  id: string,
  contacts: { input: string; output: string },
) {
  const route = new URL(page.url()).pathname
  const row = page.locator('[data-chat-session-href="' + route + '"]')
  await row.hover(waitForApp)
  await row.getByRole('button', { name: '대화 메뉴' }).click()
  await page.getByRole('menuitem', { name: '공유', exact: true }).click()
  const dialog = page.getByRole('dialog', { name: '대화 공유' })
  const path = '/api/conversations/' + id + '/share'
  const create = dialog.getByRole('button', { name: '공유 링크 만들기' })
  await clickAndWait(create, 'POST', path)
  const link = await dialog.getByRole('textbox', { name: '공유 링크' }).inputValue(waitForApp)
  const url = new URL(link)
  expect(url.origin).toBe(new URL(page.url()).origin)
  expect(url.pathname.startsWith('/shared/')).toBe(true)
  const anonymous = await browser.newContext({ storageState: { cookies: [], origins: [] } })
  try {
    const visitor = await anonymous.newPage()
    const read = () =>
      visitor.waitForResponse(
        (response) =>
          response.request().method() === 'GET' &&
          new URL(response.url()).pathname ===
            '/api/shares/' + url.pathname.slice('/shared/'.length),
        waitForApp,
      )
    const [snapshot] = await Promise.all([read(), visitor.goto(link)])
    expect(snapshot.status()).toBe(200)
    const received = await snapshot.text()
    for (const original of [contacts.input, contacts.output]) {
      expect(received.includes(original)).toBe(false)
    }
    const transcript = visitor.locator('[data-slot="moldy-shared-transcript"]')
    const item = transcript.getByRole('listitem')
    const check = async () => {
      await expect(item.filter({ hasText: 'E2E_CONVERSATION_GATE' })).toContainText(
        '[이메일]',
        waitForApp,
      )
      await expect(item.filter({ hasText: 'Gate stream complete.' })).toContainText(
        '[이메일]',
        waitForApp,
      )
      await expect(transcript).not.toContainText(contacts.input)
      await expect(transcript).not.toContainText(contacts.output)
      await expect(visitor.getByRole('textbox')).toHaveCount(0)
    }
    await check()
    await visitor.reload()
    await check()
    await clickAndWait(dialog.getByRole('button', { name: '공유 해제' }), 'DELETE', path, 204)
    await expect(create).toBeVisible(waitForApp)
    const [removed] = await Promise.all([read(), visitor.reload()])
    expect(removed.status()).toBe(404)
    await expect(visitor.getByText('공유된 대화를 찾을 수 없어요')).toBeVisible(waitForApp)
    await expect(transcript).toHaveCount(0)
  } finally {
    await anonymous.close()
  }
}
