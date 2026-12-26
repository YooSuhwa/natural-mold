import { execFileSync } from 'node:child_process'
import path from 'node:path'
import type { Page } from '@playwright/test'
import { z } from 'zod'

import ko from '../messages/ko.json'
import type { ActivityPages } from '../src/lib/types/organization-activity'
import { API_BASE, apiGetJson } from './fixtures'
import { expect, test } from './helpers/gateway-reports'

const t = ko.usage.activity

function seedHistory(agent: string, conversation: string) {
  const backend = process.env.MOLDY_BACKEND_SOURCE_ROOT ?? path.resolve('../backend')
  const output = execFileSync(
    process.env.MOLDY_GATE_PYTHON ?? path.join(backend, '.venv/bin/python'),
    [path.resolve('e2e/helpers/gateway-reports-history.py'), agent, conversation],
    { encoding: 'utf8' },
  ).trim()
  return z
    .object({
      day: z.string().regex(/^\d{4}-\d{2}-\d{2}$/),
      run_id: z.string().uuid(),
    })
    .parse(JSON.parse(output))
}

async function report<K extends keyof ActivityPages>(
  page: Page,
  base: string,
  section: K,
  params: Record<string, string>,
  action: () => Promise<unknown>,
): Promise<ActivityPages[K]> {
  const [response] = await Promise.all([
    page.waitForResponse(
      (r) => {
        const url = new URL(r.url())
        return (
          r.request().method() === 'GET' &&
          url.pathname === base + '/' + section &&
          Object.entries(params).every(([key, value]) => url.searchParams.get(key) === value)
        )
      },
      { timeout: 30_000 },
    ),
    action(),
  ])
  expect(response.status()).toBe(200)
  return response.json()
}

test('조직 사용량에서 월 합계, 비공개 비용, 전송 오류, 도구와 승인 내역을 대조한다', async ({
  page,
  reports,
  request,
}) => {
  test.setTimeout(150_000)
  const { agent, conversationId, org } = reports
  const { day, run_id: runId } = seedHistory(agent.id, conversationId)
  const base = '/api/orgs/' + org.id + '/usage'
  const title = t.title.replace('{org}', org.name)
  const section = page
    .locator('section')
    .filter({ has: page.getByRole('heading', { name: title, exact: true }) })
  const tab = (name: string) => section.getByRole('tab', { name, exact: true })
  const option = (name: string) => page.getByRole('option', { name, exact: true })
  const row = (name: string) =>
    section.getByRole('row').filter({ has: page.getByText(name, { exact: true }) })
  const group = (name: string) => section.getByRole('button', { name, exact: true })
  const dayRange = { from: day, to: day }
  const [year, month] = day.split('-').map(Number)
  const monthRange = {
    from: day.slice(0, 7) + '-01',
    to: new Date(Date.UTC(year, month, 0)).toISOString().slice(0, 10),
  }
  const legacy = z
    .object({ total_cost_usd: z.number() })
    .parse(await apiGetJson(request, API_BASE + base + '?' + new URLSearchParams(monthRange)))
  expect(legacy.total_cost_usd).toBeGreaterThanOrEqual(4.25)

  await report(page, base, 'calls', { group_by: 'purpose' }, () => page.goto('/settings/usage'))
  const preset = page.getByTestId('range-preset-select')
  await expect(preset).toContainText(ko.usage.period['30d'])
  await preset.click()
  await option(ko.usage.period.custom).click()
  const from = page.getByTestId('custom-from')
  const to = page.getByTestId('custom-to')
  await from.fill(monthRange.from)
  const total = await report(page, base, 'calls', monthRange, () => to.fill(monthRange.to))
  expect(total.total_cost_usd).toBe(legacy.total_cost_usd)
  await expect(section.locator('strong')).toHaveText('$' + legacy.total_cost_usd.toFixed(2))

  await from.fill(day)
  const calls = await report(page, base, 'calls', dayRange, () => to.fill(day))
  expect(calls.total_cost_usd).toBe(4.25)
  expect(calls.items.find((r) => r.key === 'chat')).toMatchObject({
    calls: 1,
    sends: 2,
    failed: 1,
    cost_usd: 1.5,
    cache_read_tokens: 67,
    p50_ms: 200,
    p95_ms: 290,
  })
  expect(calls.items.some((r) => ['private_chat', 'room_router'].includes(r.key))).toBe(false)
  await expect(section.locator('strong')).toHaveText('$4.25')
  await expect(row(t.purpose.chat)).toContainText('$1.50')
  await expect(row(t.purpose.chat).getByRole('cell', { name: '67', exact: true })).toBeVisible()
  await expect(row(t.purpose.memory)).toContainText('$0.00')
  await expect(row(t.purpose.workflow_node)).toContainText(t.unknown)
  for (const groupBy of ['model', 'day'] as const) {
    const data = await report(page, base, 'calls', { ...dayRange, group_by: groupBy }, () =>
      group(t.groupBy[groupBy]).click(),
    )
    const key = groupBy === 'model' ? '몰디 문서 모델' : day
    expect(data.items.find((r) => r.key === key)).toMatchObject({
      sends: 51,
      cost_usd: 1.5,
      unknown_cost_calls: 1,
    })
    await expect(row(key)).toContainText('$1.50')
    await expect(section.locator('strong')).toHaveText('$4.25')
  }

  const first = await report(page, base, 'attempts', dayRange, () => tab(t.tabs.attempts).click())
  expect(first.items.find((r) => r.provider_request_id === 'req-report')).toMatchObject({
    run_id: runId,
    first_token_ms: 80,
    cost_source: 'catalog',
    status: 'success',
    transport: 'direct',
  })
  await expect(row('req-retry')).toContainText(runId)
  await expect(row('req-retry')).toContainText('503')
  await expect(row('req-report')).toContainText(t.status.success)
  await expect(row('req-memory-52')).toHaveCount(0)
  const cursor = z.string().min(1).parse(first.next_cursor)
  const last = await report(page, base, 'attempts', { ...dayRange, cursor }, () =>
    group(t.more).click(),
  )
  expect(last.next_cursor).toBeNull()
  const attempts = first.items.concat(last.items)
  expect(attempts.some((r) => ['private_chat', 'room_router'].includes(r.purpose))).toBe(false)
  await expect(row('req-memory-52')).toBeVisible()
  await expect(group(t.more)).toHaveCount(0)
  const filter = section.getByLabel(t.column.error, { exact: true })
  await filter.click()
  const failed = await report(page, base, 'attempts', { ...dayRange, error_kind: 'server' }, () =>
    option(t.errors.server).click(),
  )
  expect(failed.items).toContainEqual(
    expect.objectContaining({
      http_status: 503,
      error_kind: 'server',
      provider_request_id: 'req-retry',
    }),
  )
  await expect(row('req-retry')).toContainText(t.errors.server)
  await expect(row('req-report')).toHaveCount(0)
  await filter.click()
  await option(t.errors.auth).click()
  await expect(section.getByText(t.empty)).toBeVisible()
  await filter.click()
  await option(t.allErrors).click()
  await expect(row('req-report')).toBeVisible()

  const tools = await report(page, base, 'tools', dayRange, () => tab(t.tabs.tools).click())
  expect(tools.items.find((r) => r.resource_key === 'mail:send')).toMatchObject({ refused: 1 })
  await expect(row('현재 시각 확인')).toContainText('250 ms')
  await expect(row('메일 발송').getByRole('cell').nth(3)).toHaveText('1')
  const approvals = await report(page, base, 'approvals', dayRange, () =>
    tab(t.tabs.approvals).click(),
  )
  expect(approvals.items.find((r) => r.risk_tier === 2)).toMatchObject({
    asked: 1,
    rejected: 1,
    approved: 0,
    expired: 0,
    p50_seconds: 5,
  })
  await expect(row('2등급')).toContainText('100%')
  await expect(row('2등급')).toContainText('5초')
  await report(page, base, 'calls', { group_by: 'purpose' }, () => page.reload())
  await expect(tab(t.tabs.calls)).toHaveAttribute('aria-selected', 'true')
  await preset.click()
  await option(ko.usage.period.custom).click()
  await from.fill(day)
  await report(page, base, 'calls', dayRange, () => to.fill(day))
  await expect(section.locator('strong')).toHaveText('$4.25')
  await expect(row(t.purpose.workflow_node)).toContainText(t.unknown)
})

test('일반 구성원은 개인 사용량을 조회하고 조직의 상세 내역에는 접근할 수 없다', async ({
  member: actor,
  reports,
}) => {
  const member = actor.page
  const base = '/api/orgs/' + reports.org.id + '/usage/'
  const requests: string[] = []
  member.on('request', (r) => {
    const path = new URL(r.url()).pathname
    if (path.startsWith(base)) requests.push(path)
  })
  await Promise.all([
    member.waitForResponse((r) => new URL(r.url()).pathname === '/api/me/usage/daily' && r.ok()),
    member.waitForResponse(
      (r) => new URL(r.url()).pathname === '/api/tenants/' + reports.org.tenant_id && r.ok(),
    ),
    member.goto('/settings/usage'),
  ])
  await expect(member.getByText(ko.usage.tableTitle, { exact: true })).toBeVisible()
  await expect(member.getByRole('tab', { name: t.tabs.attempts })).toHaveCount(0)
  expect(requests).toEqual([])
  for (const tab of ['calls', 'attempts', 'tools', 'approvals']) {
    expect((await member.request.get(API_BASE + base + tab)).status(), tab).toBe(403)
  }
})
