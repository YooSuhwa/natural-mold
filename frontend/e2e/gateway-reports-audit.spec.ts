import type { Page } from '@playwright/test'
import ko from '../messages/ko.json'
import type { AuditEventPage } from '../src/lib/types/audit'
import { API_BASE, apiDeleteOk } from './fixtures'
import { createMemberAgent, expect, test } from './helpers/gateway-reports'

const t = ko.appSettings.audit

async function filter(page: Page, path: string, action: string): Promise<AuditEventPage> {
  await page.getByLabel(t.filters.action, { exact: true }).fill(action)
  const [response] = await Promise.all([
    page.waitForResponse((r) => {
      const url = new URL(r.url())
      return (
        url.pathname === path &&
        url.searchParams.get('action') === action &&
        (path === '/api/audit-events'
          ? url.searchParams.get('scope') === 'mine'
          : url.searchParams.get('view') === 'summary')
      )
    }),
    page.getByRole('button', { name: t.filters.apply }).click(),
  ])
  expect(response.status()).toBe(200)
  return response.json()
}

test('개인 활동 기록과 회사 감사 요약에서 같은 에이전트 생성 기록을 다시 확인한다', async ({
  page,
  reports,
}) => {
  test.setTimeout(120_000)
  const { agent, actorId, org } = reports
  const tenant = '/api/tenants/' + org.tenant_id
  const [policy] = await Promise.all([
    page.waitForResponse((r) => new URL(r.url()).pathname === tenant + '/policies'),
    page.goto('/settings/company/policies'),
  ])
  expect(policy.status()).toBe(200)
  expect(await policy.json()).toMatchObject({ audit_retention_days: 365 })
  const days = page.getByLabel(ko.orgAdmin.companySettings.policies.retention.label)
  await expect(days).toHaveValue('365')
  await expect(days).toHaveAttribute('min', '90')
  await expect(days).toHaveAttribute('max', '3650')

  await page.goto('/settings/audit')
  const personal = await filter(page, '/api/audit-events', 'agent.create')
  const event = personal.items.find((record) => record.target_id === agent.id)
  if (!event) throw new Error('생성한 에이전트의 개인 활동 기록을 찾을 수 없습니다.')
  expect(event).toMatchObject({
    actor_user_id: actorId,
    target_name_snapshot: agent.name,
    outcome: 'success',
  })
  await page.getByRole('button').filter({ hasText: agent.name }).click()
  const detail = page
    .locator('aside')
    .filter({ has: page.getByRole('heading', { name: 'agent.create' }) })
  await expect(detail).toContainText(agent.name)

  await page.goto('/settings/company/audit')
  const auditPath = tenant + '/audit-events'
  await filter(page, auditPath, 'agent.no_matching_event')
  await expect(page.getByText(t.empty)).toBeVisible()
  const summary = await filter(page, auditPath, 'agent.create')
  expect(summary.items.find((record) => record.id === event.id)).toMatchObject({
    actor_user_id: actorId,
    action: 'agent.create',
    outcome: 'success',
    target_type: 'agent',
    target_name_snapshot: null,
    actor_email_snapshot: null,
    ip_address: null,
    metadata: null,
  })
  const row = page.getByRole('button').filter({ hasText: event.id })
  await row.click()
  await expect(detail).toContainText(event.id)
  await expect(detail).toContainText(actorId)
  await expect(detail).not.toContainText(agent.name)
  await page.reload()
  await filter(page, auditPath, 'agent.create')
  await expect(row).toContainText(t.outcomes.success)
  await row.click()
  await expect(detail).toContainText(event.id)
})

test('일반 구성원은 회사 감사 기록 대신 자신의 활동 기록을 조회한다', async ({
  member,
  reports,
}) => {
  const { page, userId, csrf } = member
  await page.goto('/settings/company/audit')
  await expect(page.getByText(t.companyDenied)).toBeVisible()
  await expect(page.getByRole('button', { name: t.downloadAgentRegister })).toHaveCount(0)
  const tenant = API_BASE + '/api/tenants/' + reports.org.tenant_id
  expect((await page.request.get(tenant + '/audit-events?view=summary')).status()).toBe(403)
  const ownAgent = await createMemberAgent(member, reports.modelId)
  await apiDeleteOk(page.request, API_BASE + '/api/agents/' + ownAgent.id, csrf)
  await page.goto('/settings/audit')
  const own = await filter(page, '/api/audit-events', 'agent.create')
  expect(own.items.some((event) => event.target_id === reports.agent.id)).toBe(false)
  expect(own.items.find((event) => event.target_id === ownAgent.id)).toMatchObject({
    actor_user_id: userId,
    target_name_snapshot: ownAgent.name,
  })
  await expect(page.getByRole('button').filter({ hasText: ownAgent.name })).toBeVisible()
  await expect(page.getByRole('button').filter({ hasText: reports.agent.name })).toHaveCount(0)
})
