import type { APIRequestContext } from '@playwright/test'
import { z } from 'zod'
import ko from '../messages/ko.json'
import { API_BASE, apiGetJson, apiJson, dismissWelcomeDialogs, expect } from './fixtures'
import { companyPolicyUrl } from './helpers/company-guardrails'
import { send, slow, waitIdle } from './helpers/gateway-approval'
import { callNames, test, type Tool } from './helpers/gateway-approval-http'
import { allowTool, clearPolicy, editPolicy, p, raiseTier } from './helpers/gateway-approval-policy'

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
    await approve(daily.weather.name)
    await expect(answer).toBeVisible(slow)
    await waitIdle(request, chat)
    expect(daily.visits).toEqual(['/weather', '/rates'])

    await send(page, names.prompt + ' 다시 조회')
    await expect(
      card.filter({ hasText: daily.weather.name }).last().getByTestId('approval-approve-button'),
    ).toBeEnabled(slow)
    expect(daily.visits).toEqual(['/weather', '/rates'])
    const other = await page.context().newPage()
    try {
      await dismissWelcomeDialogs(other)
      const stale = await editPolicy(other, url, tool, true)
      await stale.editor.getByLabel(p.limitLabel).fill('10')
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
    await approve(daily.weather.name)
    await expect(
      card.filter({ hasText: tool.name }).last().getByTestId('approval-approve-button'),
    ).toBeEnabled(slow)
    expect(daily.visits).toEqual(['/weather', '/rates', '/weather'])
    await page.reload()
    await approve(tool.name)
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
    await prior.editor.getByLabel(p.limitLabel).fill('10')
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
    await cards
      .filter({ hasText: daily.weather.name })
      .getByTestId('approval-approve-button')
      .click()
    const review = cards.filter({ hasText: tool.name })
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
