import type { APIRequestContext } from '@playwright/test'

import { z } from 'zod'
import { test, expect, API_BASE, apiGetJson, apiJson, isRecord, loginApi } from '../fixtures'


export async function companyPolicyUrl(request: APIRequestContext): Promise<string> {
  const rows = await apiGetJson(request, `${API_BASE}/api/me/organizations`)
  const list = Array.isArray(rows) ? rows.filter(isRecord) : []
  const home = list.find((row) => row.is_active === true) ?? list[0]
  if (!home || typeof home.tenant_id !== 'string') throw new Error('no organization')
  return `${API_BASE}/api/tenants/${home.tenant_id}/guardrails`
}

export type SavedCompanyPolicy = { url: string; body: Record<string, unknown> }

export async function saveCompanyPolicy(request: APIRequestContext): Promise<SavedCompanyPolicy> {
  await loginApi(request)
  const url = await companyPolicyUrl(request)
  const current = await apiGetJson(request, url)
  if (!isRecord(current)) throw new Error('guardrail policy is not an object')
  return {
    url,
    body: {
      mode: current.mode,
      default_template: current.default_template ?? null,
      locked_rules: current.locked_rules ?? [],
      tool_risk: current.tool_risk ?? {},
      always_ask_tools: current.always_ask_tools ?? [],
    },
  }
}

export async function restoreCompanyPolicy(
  request: APIRequestContext,
  saved: SavedCompanyPolicy,
): Promise<void> {
  const csrf = await loginApi(request)
  const current = await apiGetJson(request, saved.url)
  const version = isRecord(current) ? String(current.updated_at) : ''
  await apiJson(
    await request.put(saved.url, {
      headers: { ...csrf, 'If-Match': `"${version.replace(/Z$/, '+00:00')}"` },
      data: saved.body,
    }),
    'restore guardrail policy',
  )
}

const gateResponse = z.object({
  configured: z.record(z.string(), z.unknown()),
  effective: z.object({ web_output: z.string() }),
})

export function usePublishedWebProtection() {
  let restore: ((admin: APIRequestContext) => Promise<void>) | undefined

  test.beforeAll(async ({ request }) => {
    if (!process.env.MOLDY_TEST_RUN_ROOT || process.env.E2E_LANE !== 'scripted') {
      throw new Error('Publishing a test policy requires an isolated scripted installation')
    }
    const headers = await loginApi(request)
    const url = (await companyPolicyUrl(request)) + '/conversation-gate'
    const current = await request.get(url)
    const { configured, effective } = gateResponse.parse(await apiJson(current, 'read conversation policy'))
    const save = async (
      admin: APIRequestContext,
      csrf: Record<string, string>,
      version: string,
      data: Record<string, unknown>,
    ) => {
      const response = await admin.put(url, { headers: { ...csrf, 'If-Match': version }, data })
      return gateResponse.parse(await apiJson(response, 'save conversation policy'))
    }
    const published = await save(request, headers, current.headers().etag, {
      ...configured,
      web_mode: 'enforce',
      prohibit_original: true,
    })
    restore = async (admin) => {
      const csrf = await loginApi(admin)
      const latest = await admin.get(url)
      const previous = effective.web_output === 'not_applied'
        ? { ...configured, web_mode: 'off', prohibit_original: false }
        : configured
      const restored = await save(admin, csrf, latest.headers().etag, previous)
      expect(restored.configured).toEqual(previous)
    }
    expect(published.effective.web_output).toBe('enforce')
  })

  test.afterAll(async ({ request }) => {
    await restore?.(request)
  })
}
