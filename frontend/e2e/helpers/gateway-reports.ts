import { randomUUID } from 'node:crypto'
import type { Page } from '@playwright/test'
import { z } from 'zod'

import {
  API_BASE,
  apiDeleteOk,
  apiGetJson,
  apiPostJson,
  dismissWelcomeDialogs,
  expect as baseExpect,
  loginApi,
  test as base,
  type CsrfHeaders,
} from '../fixtures'
import { registerOrgMember } from './member-session'
import { scriptedModelId } from './scripted-model'

const entity = z.object({ id: z.string().uuid() })
const organization = entity.extend({
  tenant_id: z.string().uuid(),
  name: z.string(),
  is_active: z.boolean(),
})

type Reports = {
  org: z.infer<typeof organization>
  actorId: string
  csrf: CsrfHeaders
  modelId: string
  agent: { id: string; name: string }
  conversationId: string
  chatPath: string
}

type Member = { page: Page; userId: string; csrf: CsrfHeaders }

export const expect = baseExpect.configure({ timeout: 30_000 })
export const reportPrompt = '회의 전과 후의 결정 사항을 구분해 정리하세요.'

export async function createMemberAgent(member: Member, modelId: string) {
  return entity.extend({ name: z.string() }).parse(
    await apiPostJson(member.page.request, API_BASE + '/api/agents', member.csrf, {
      name: '자료 정리 ' + randomUUID().slice(0, 8),
      model_id: modelId,
      system_prompt: reportPrompt,
    }),
  )
}

export const test = base.extend<{ reports: Reports; member: Member }>({
  reports: async ({ request }, provide) => {
    const csrf = await loginApi(request)
    const org = organization
      .array()
      .parse(await apiGetJson(request, API_BASE + '/api/me/organizations'))
      .find((row) => row.is_active)
    if (!org) throw new Error('사용량을 확인할 활성 조직이 없습니다.')
    const actorId = entity.parse(await apiGetJson(request, API_BASE + '/api/auth/me')).id
    const modelId = await scriptedModelId(request)
    const agent = entity.extend({ name: z.string() }).parse(
      await apiPostJson(request, API_BASE + '/api/agents', csrf, {
        name: '회의 기록, ' + randomUUID().slice(0, 8),
        system_prompt: reportPrompt,
        model_id: modelId,
      }),
    )
    const path = '/agents/' + agent.id
    try {
      const conversationId = entity.parse(
        await apiPostJson(request, API_BASE + '/api' + path + '/conversations', csrf, {
          title: '회의 안건과 결정 사항',
        }),
      ).id
      await provide({
        org,
        actorId,
        csrf,
        modelId,
        agent,
        conversationId,
        chatPath: path + '/conversations/' + conversationId,
      })
    } finally {
      await apiDeleteOk(request, API_BASE + '/api' + path, csrf)
    }
  },

  member: async ({ browser, request, baseURL, reports }, provide) => {
    const context = await browser.newContext({
      baseURL,
      locale: 'ko-KR',
      storageState: { cookies: [], origins: [] },
    })
    try {
      const page = await context.newPage()
      await dismissWelcomeDialogs(page)
      const member = await registerOrgMember(page, request, reports.csrf)
      const csrf = { 'X-CSRF-Token': member.csrf_token }
      await apiPostJson(page.request, API_BASE + '/api/me/active-org', csrf, {
        org_id: reports.org.id,
      })
      expect(
        await apiGetJson(page.request, API_BASE + '/api/tenants/' + reports.org.tenant_id),
      ).toMatchObject({
        access: 'member',
      })
      await provide({ page, userId: member.user.id, csrf })
    } finally {
      await context.close()
    }
  },
})
