import { randomUUID } from 'node:crypto'
import type { APIRequestContext, Locator, Page } from '@playwright/test'
import JSZip from 'jszip'
import { z } from 'zod'
import { API_BASE, apiGetJson, apiJson, apiPostJson, expect, type CsrfHeaders } from '../fixtures'

const root = API_BASE + '/api/skill-intakes'
const digest = z.string().regex(/^[a-f0-9]{64}$/)
const pending = z.object({ id: z.string().uuid(), state: z.string() })
const inspected = pending.extend({
  allowed_actions: z.array(z.string()),
  report_digest: digest,
  decision_digest: digest,
  inspection: z.object({ complete: z.literal(true), missing_checks: z.tuple([]) }),
})
const committed = z.object({
  skill_id: z.string().uuid(),
  revision_id: z.string().uuid(),
  report_digest: digest,
  decision_digest: digest,
  marketplace_installation_id: z.string().uuid().optional(),
})

async function waitForInspection(request: APIRequestContext, row: unknown) {
  const { id } = pending.parse(row)
  const url = root + '/' + id
  let current: unknown
  await expect
    .poll(
      async () => {
        current = await apiGetJson(request, url)
        return pending.parse(current).state
      },
      { timeout: 30_000 },
    )
    .not.toBe('inspecting')
  expect(current).toMatchObject({ id, state: 'ready' })
  return inspected.parse(current)
}

async function commitIntake(request: APIRequestContext, headers: CsrfHeaders, row: unknown) {
  const result = await waitForInspection(request, row)
  const url = root + '/' + result.id
  const confirmed = result.allowed_actions.includes('confirm_and_commit')
  if (!confirmed) expect(result.allowed_actions).toContain('commit')
  const proof = { report_digest: result.report_digest, decision_digest: result.decision_digest }
  const installed = committed.parse(
    await apiPostJson(
      request,
      url + '/commit',
      { ...headers, 'Idempotency-Key': randomUUID() },
      { ...proof, confirmed },
    ),
  )
  expect(installed).toMatchObject(proof)
  return installed
}

export async function installInspectedSkill(
  request: APIRequestContext,
  headers: CsrfHeaders,
  itemId: string,
  versionId?: string,
) {
  const version =
    versionId ??
    z
      .object({ latest_version: z.object({ id: z.string().uuid() }) })
      .parse(await apiGetJson(request, API_BASE + '/api/marketplace/items/' + itemId))
      .latest_version.id
  const row = await apiPostJson(
    request,
    root + '/marketplace',
    { ...headers, 'Idempotency-Key': randomUUID() },
    { item_id: itemId, version_id: version, install_mode: 'reuse_or_update' },
  )
  const installed = await commitIntake(request, headers, row)
  return {
    id: z.string().uuid().parse(installed.marketplace_installation_id),
    installed_skill_id: installed.skill_id,
  }
}

export async function createInspectedSkill(
  request: APIRequestContext,
  headers: CsrfHeaders,
  source: 'text' | 'builder',
  body: Record<string, string>,
) {
  const row = await apiPostJson(
    request,
    root + '/' + source,
    { ...headers, 'Idempotency-Key': randomUUID() },
    body,
  )
  const { skill_id } = await commitIntake(request, headers, row)
  return { id: skill_id }
}

export async function acceptInstallationPlan(page: Page) {
  const check = page.getByRole('button', { name: '필요한 연결 확인', exact: true })
  await expect(check).toBeEnabled()
  await check.click()
  const consent = page.getByRole('button', {
    name: '선택한 항목과 권한에 동의하고 계속',
    exact: true,
  })
  await expect(consent).toBeEnabled()
  await consent.click()
}

export async function inspectFromDialog(
  page: Page,
  dialog: Locator,
  itemId: string,
  versionId: string,
  existing?: string,
  review = false,
) {
  const pendingResponse = page.waitForResponse(
    (r) => r.url() === root + '/marketplace' && r.request().method() === 'POST',
  )
  await dialog.getByRole('button', { name: '검사 시작', exact: true }).click()
  if (review) await acceptInstallationPlan(page)
  const response = await pendingResponse
  expect(response.request().postDataJSON()).toMatchObject({
    item_id: itemId,
    version_id: versionId,
    install_mode: existing ? 'overwrite_existing' : 'reuse_or_update',
    ...(existing ? { installation_id: existing } : {}),
  })
  const result = await waitForInspection(
    page.request,
    await apiJson(response, 'Inspect marketplace skill'),
  )
  await page.waitForURL('**/skills')
  const section = page
    .locator('section')
    .filter({ has: page.getByRole('status', { name: '' }).filter({ hasText: '검사 완료' }) })
    .last()
  const confirm = result.allowed_actions.includes('confirm_and_commit')
  if (existing) expect(confirm).toBe(true)
  const button = section.getByRole('button', {
    name: existing ? '이 버전으로 덮어쓰기' : confirm ? '확인 후 설치' : '이 버전 설치',
    exact: true,
  })
  if (confirm) {
    await expect(button).toBeDisabled()
    await section.getByRole('checkbox').check()
  }
  const done = page.waitForResponse(
    (r) => r.url() === root + '/' + result.id + '/commit' && r.request().method() === 'POST',
  )
  await button.click()
  const receipt = committed.parse(await apiJson(await done, 'Commit inspected marketplace skill'))
  expect(receipt.report_digest).toEqual(result.report_digest)
  expect(receipt.decision_digest).toEqual(result.decision_digest)
  const id = z.string().uuid().parse(receipt.marketplace_installation_id)
  if (existing) expect(id).toBe(existing)
  await expect(button).toBeHidden()
  await expect(page.locator(`a[href="/skills/${receipt.skill_id}/source"]`)).toBeVisible()
  await page.goto('/marketplace/' + itemId)
  await expect(
    page.getByRole('button', { name: existing ? '열기' : '설정', exact: true }),
  ).toBeVisible()
  const detail = await apiGetJson(page.request, API_BASE + '/api/marketplace/items/' + itemId)
  expect(detail).toMatchObject({
    latest_version: { id: versionId },
    installation: {
      installation_id: id,
      installed_resource_id: receipt.skill_id,
      dirty: false,
      update_available: false,
    },
  })
  return { id, installed_skill_id: receipt.skill_id }
}

export async function installInspectedPackage(
  request: APIRequestContext,
  headers: CsrfHeaders,
  slug: string,
  content: string,
) {
  const file = new JSZip().file('SKILL.md', content)
  const response = await request.post(root, {
    headers: { ...headers, 'Idempotency-Key': randomUUID() },
    multipart: {
      file: {
        name: slug + '.skill',
        mimeType: 'application/zip',
        buffer: await file.generateAsync({ type: 'nodebuffer' }),
      },
    },
  })
  const receipt = await commitIntake(
    request,
    headers,
    await apiJson(response, 'Submit skill package'),
  )
  const installed = await apiGetJson(request, API_BASE + '/api/skills/' + receipt.skill_id)
  return z
    .object({ id: z.literal(receipt.skill_id), slug: z.literal(slug), kind: z.literal('package') })
    .parse(installed)
}
