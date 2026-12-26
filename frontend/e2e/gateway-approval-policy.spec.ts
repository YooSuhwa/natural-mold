import type { APIRequestContext, Page } from '@playwright/test'
import { z } from 'zod'
import ko from '../messages/ko.json'
import { API_BASE, apiGetJson, apiJson, dismissWelcomeDialogs, expect } from './fixtures'
import { companyPolicyUrl } from './helpers/company-guardrails'
import { button, send, slow, waitIdle, type Resources } from './helpers/gateway-approval'
import { callNames, detail, test, type Tool } from './helpers/gateway-approval-http'

const p = ko.guardrails.toolPolicies
const policy = z.object({
  resource_key: z.string(),
  preapprove_tier3: z.boolean(),
  preapproval_stale: z.boolean(),
})
const policies = z.object({ policies: z.array(policy) })

async function raiseTier(page: Page, tool: Tool) {
  const dialog = await detail(page, tool)
  await expect(dialog).toContainText('기본 2등급 · 적용 2등급', slow)
  const tier = dialog.getByRole('combobox', { name: p.tierField })
  await expect(tier.locator('option[value="1"]')).toHaveCount(0)
  await tier.selectOption('3')
  const [saved] = await Promise.all([
    page.waitForResponse(
      (r) =>
        r.url() === API_BASE + '/api/tools/' + tool.id + '/risk-tier' &&
        r.request().method() === 'PUT',
      slow,
    ),
    button(dialog, p.tierRaise).click(),
  ])
  expect(await apiJson(saved, '도구 위험 등급 변경')).toMatchObject({
    base_tier: 2,
    effective_tier: 3,
  })
  await expect(dialog).toContainText('기본 2등급 · 적용 3등급', slow)
}

async function editPolicy(page: Page, url: string, tool: Tool, enabled: boolean | 'stale') {
  const key = 'tool:' + tool.id
  const [listed] = await Promise.all([
    page.waitForResponse((r) => r.url() === url && r.request().method() === 'GET', slow),
    page.goto('/settings/company/guardrails'),
  ])
  const version = await listed.headerValue('etag')
  expect(version).toBeTruthy()
  const saved = policies
    .parse(await apiJson(listed, '도구별 정책 목록'))
    .policies.find((item) => item.resource_key === key)
  const add = page.getByRole('combobox', { name: p.add, exact: true })
  await expect(add).toBeEnabled(slow)
  if (enabled) {
    expect(saved).toMatchObject({
      preapprove_tier3: enabled === true,
      preapproval_stale: enabled === 'stale',
    })
    const edit = button(page, p.editOf.replace('{tool}', tool.name))
    await expect(page.getByRole('listitem').filter({ has: edit })).toContainText(
      enabled === 'stale' ? p.preapprovalStale : p.preapproved,
      slow,
    )
    await edit.click()
  } else {
    expect(saved).toBeUndefined()
    await add.selectOption(key)
  }
  const editor = page.locator('[data-tool-policy-editor="' + key + '"]')
  await expect(editor).toContainText('기본 2등급 · 적용 3등급', slow)
  const toggle = editor.getByRole('checkbox', { name: p.preapprove, exact: true })
  await expect(toggle).toBeChecked({ checked: enabled === true })
  if (enabled === 'stale') await expect(editor).toContainText(p.preapprovalChanged)
  const submit = button(editor, p.save)
  async function save() {
    const path = url + '/' + encodeURIComponent(key)
    const [saved] = await Promise.all([
      page.waitForResponse((r) => r.url() === path && r.request().method() === 'PUT', slow),
      submit.click(),
    ])
    expect(await saved.request().headerValue('if-match')).toBe(version)
    return saved
  }
  return { toggle, editor, submit, save, version }
}

async function allowTool(page: Page, url: string, tool: Tool) {
  const fresh = await editPolicy(page, url, tool, false)
  await fresh.toggle.click()
  const consent = fresh.editor.getByRole('checkbox', { name: p.preapproveConfirm })
  await expect(consent).not.toBeChecked()
  await expect(fresh.submit).toBeDisabled()
  await consent.click()
  const enabled = await fresh.save()
  expect(enabled.request().postDataJSON()).toMatchObject({
    preapprove_tier3: true,
    tool_fingerprint: tool.tool_fingerprint,
  })
  expect(await apiJson(enabled, '사전 허용')).toMatchObject({
    policy: { preapprove_tier3: true, preapproval_stale: false },
  })
  await expect(fresh.editor).toBeHidden(slow)
  return fresh
}

async function clearPolicy(
  request: APIRequestContext,
  url: string,
  tool: Tool,
  resources: Resources,
) {
  const key = 'tool:' + tool.id
  const current = await request.get(url)
  const rows = policies.parse(await apiJson(current, '정리할 정책 확인'))
  if (!rows.policies.some((row) => row.resource_key === key)) return
  const removed = await request.put(url + '/' + encodeURIComponent(key), {
    headers: { ...resources.csrf, 'If-Match': current.headers().etag },
    data: { preapprove_tier3: false },
  })
  expect(await apiJson(removed, '시험 정책 정리')).toMatchObject({ policy: null })
}

async function verifyChanges(request: APIRequestContext, guardrails: string, tool: Tool) {
  const base = guardrails.replace(/\/guardrails$/, '/audit-events?view=detail&limit=50&action=')
  const admin = z
    .object({ id: z.string().uuid() })
    .parse(await apiGetJson(request, API_BASE + '/api/auth/me'))
  const event = z.object({
    actor_user_id: z.literal(admin.id),
    target_id: z.string().nullable(),
    outcome: z.string(),
    metadata: z.object({
      before: z.record(z.string(), z.unknown()),
      after: z.record(z.string(), z.unknown()),
    }),
  })
  async function changes(action: string, property: string) {
    const body = z
      .object({ items: z.array(z.unknown()) })
      .parse(await apiGetJson(request, base + action))
    return body.items
      .filter(
        (item) => z.object({ target_id: z.literal('tool:' + tool.id) }).safeParse(item).success,
      )
      .map((item) => {
        const row = event.parse(item)
        expect(row.outcome).toBe('success')
        return [row.metadata.before[property], row.metadata.after[property]]
      })
  }
  expect(await changes('tool.risk_tier_updated', 'effective_tier')).toEqual([[2, 3]])
  expect(await changes('resource_policy.updated', 'preapprove_tier3')).toEqual([
    [true, false],
    [false, true],
  ])
}

test('사전 허용을 해제한 뒤 오래된 설정으로 되돌릴 수 없고 대화 재개 시 다시 승인한다', async ({
  page,
  request,
  resources,
  daily,
}) => {
  test.setTimeout(270_000)
  const guardrails = await companyPolicyUrl(request)
  const url = guardrails + '/tool-policies'
  const tool = daily.rates
  await raiseTier(page, tool)
  const agent = await resources.agent('지점 통계 확인', { tool_ids: [daily.weather.id, tool.id] })
  const names = await callNames(request, agent, daily)
  const chat = await resources.conversation(agent, '지점 통계 비교')
  const answer = page.getByText('날씨와 환율 조회를 마쳤습니다.', { exact: true })
  const card = page.getByRole('group', { name: ko.chat.approval.approvalRequired, exact: true })
  const approve = async (name: string) => {
    const pending = card.filter({ hasText: name }).last()
    await expect(pending).toContainText(daily.origin, slow)
    await pending.getByTestId('approval-approve-button').click()
  }
  try {
    const fresh = await allowTool(page, url, tool)

    await page.goto(chat.path)
    await send(page, names.prompt)
    await approve(names.weather)
    await expect(answer).toBeVisible(slow)
    await waitIdle(request, chat)
    expect(daily.visits).toEqual(['/weather', '/rates'])

    await send(page, names.prompt + ' 다시 조회')
    await expect(
      card.filter({ hasText: names.weather }).last().getByTestId('approval-approve-button'),
    ).toBeEnabled(slow)
    expect(daily.visits).toEqual(['/weather', '/rates'])
    const other = await page.context().newPage()
    try {
      await dismissWelcomeDialogs(other)
      const stale = await editPolicy(other, url, tool, true)
      await stale.editor
        .getByRole('combobox', { name: p.enabled.label, exact: true })
        .selectOption('on')
      const current = await editPolicy(page, url, tool, true)
      expect(current.version).toBe(stale.version)
      expect(current.version).not.toBe(fresh.version)
      await current.toggle.click()
      const revoked = await current.save()
      expect(revoked.request().postDataJSON()).toMatchObject({ preapprove_tier3: false })
      expect(await apiJson(revoked, '사전 허용 해제')).toMatchObject({ policy: null })
      await expect(current.editor).toBeHidden(slow)
      const conflict = await stale.save()
      expect(conflict.status()).toBe(409)
      expect(await conflict.json()).toMatchObject({ error: { code: 'stale_version' } })
    } finally {
      await other.close()
    }
    await editPolicy(page, url, tool, false)
    await page.goto(chat.path)
    await approve(names.weather)
    await expect(
      card.filter({ hasText: names.rates }).last().getByTestId('approval-approve-button'),
    ).toBeEnabled(slow)
    expect(daily.visits).toEqual(['/weather', '/rates', '/weather'])
    await page.reload()
    await approve(names.rates)
    await expect(answer).toHaveCount(2, slow)
    await waitIdle(request, chat)
    await page.reload()
    await expect(answer).toHaveCount(2, slow)
    expect(daily.visits).toEqual(['/weather', '/rates', '/weather', '/rates'])
    await verifyChanges(request, guardrails, tool)
  } finally {
    await clearPolicy(request, url, tool, resources)
  }
})

test('사전 허용한 도구의 주소가 달라지면 옛 화면의 저장을 막고 실행 전에 다시 묻는다', async ({
  page,
  request,
  resources,
  daily,
}) => {
  test.setTimeout(210_000)
  const url = (await companyPolicyUrl(request)) + '/tool-policies'
  const tool = daily.rates
  await raiseTier(page, tool)
  const agent = await resources.agent('지점 자료 재확인', { tool_ids: [daily.weather.id, tool.id] })
  const names = await callNames(request, agent, daily)
  const chat = await resources.conversation(agent, '지점 통계 변경 확인')
  try {
    await allowTool(page, url, tool)
    const prior = await editPolicy(page, url, tool, true)
    await prior.editor
      .getByRole('combobox', { name: p.enabled.label, exact: true })
      .selectOption('on')
    const destination = '/rates?source=branch'
    const changed = await request.patch(API_BASE + '/api/tools/' + tool.id, {
      headers: resources.csrf,
      data: { parameters: { method: 'GET', url: daily.origin + destination } },
    })
    expect(await apiJson(changed, '조회 주소 변경')).toMatchObject({
      effective_tier: 3,
      tool_fingerprint: expect.not.stringMatching(tool.tool_fingerprint),
    })
    const conflict = await prior.save()
    expect(conflict.status()).toBe(409)
    expect(await conflict.json()).toMatchObject({ error: { code: 'stale_tool_fingerprint' } })
    await editPolicy(page, url, tool, 'stale')
    await page.goto(chat.path)
    await send(page, names.prompt)
    const cards = page.getByRole('group', { name: ko.chat.approval.approvalRequired, exact: true })
    await cards.filter({ hasText: names.weather }).getByTestId('approval-approve-button').click()
    const review = cards.filter({ hasText: names.rates })
    await expect(review).toContainText(daily.origin, slow)
    await expect(review).not.toContainText('source=branch')
    expect(daily.visits).toEqual(['/weather'])
    await review.getByTestId('approval-approve-button').click()
    const answer = page.getByText('날씨와 환율 조회를 마쳤습니다.', { exact: true })
    await expect(answer).toBeVisible(slow)
    await waitIdle(request, chat)
    await page.reload()
    await expect(answer).toBeVisible(slow)
    expect(daily.visits).toEqual(['/weather', destination])
  } finally {
    await clearPolicy(request, url, tool, resources)
  }
})
