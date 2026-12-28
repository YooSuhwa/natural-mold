import { z } from 'zod'
import ko from '../messages/ko.json'
import { API_BASE, apiGetJson, apiJson, apiPostJson, expect } from './fixtures'
import { companyPolicyUrl } from './helpers/company-guardrails'
import { captureResourcePage } from './helpers/capture-resource-page'
import { button, slow } from './helpers/gateway-approval'
import { callNames, test } from './helpers/gateway-approval-http'
import { allowTool, clearPolicy, raiseTier } from './helpers/gateway-approval-policy'

const labels = ko.agent.schedule
const resource = z.object({ id: z.string().uuid() })
const firing = resource.extend({ conversation_id: z.string().uuid() })
const waiting = z.object({ items: z.array(z.object({ conversation_id: z.string().nullable() })) })

test('예약 실행의 3등급 도구는 승인함에서 승인한 뒤 실행하고, 넘어가기로 바꾸면 묻지 않고 건너뛴다', async ({
  page,
  request,
  resources,
  daily,
}, testInfo) => {
  test.setTimeout(330_000)
  const url = (await companyPolicyUrl(request)) + '/tool-policies'
  const tool = daily.weather
  await raiseTier(page, tool)
  const agent = await resources.agent('아침 지점 통계', {
    tool_ids: [tool.id, daily.rates.id],
    identity_mode: 'fixed',
  })
  const names = await callNames(request, agent, daily)
  const name = '매일 아침 지점 통계 ' + agent.id.slice(0, 8)
  const trigger = resource.parse(
    await apiPostJson(request, API_BASE + '/api/agents/' + agent.id + '/triggers', resources.csrf, {
      name,
      trigger_type: 'interval',
      schedule_config: { interval_minutes: 720 },
      input_message: names.prompt,
    }),
  )
  const row = page.getByRole('row').filter({ hasText: name })
  const unfinished = page.getByText('요청한 조회를 마치지 못했습니다.', { exact: true })

  async function requests(conversation: string) {
    const body = await apiGetJson(request, API_BASE + '/api/approvals?status=pending')
    return waiting.parse(body).items.filter((item) => item.conversation_id === conversation).length
  }
  async function runNow() {
    await page.goto('/settings/schedules')
    const [started] = await Promise.all([
      page.waitForResponse(
        (r) =>
          r.url() === API_BASE + '/api/triggers/' + trigger.id + '/run-now' &&
          r.request().method() === 'POST',
        slow,
      ),
      button(row, ko.scheduleCenter.actions.runNow).click(slow),
    ])
    const { conversation_id: id } = firing.parse(await apiJson(started, '예약 즉시 실행'))
    return { id, path: '/agents/' + agent.id + '/conversations/' + id }
  }
  async function asked(run: { id: string; path: string }, toolName: string) {
    await expect.poll(() => requests(run.id), slow).toBe(1)
    await page.goto('/approvals')
    const card = page
      .getByRole('main')
      .getByRole('listitem')
      .filter({ has: page.locator('a[href="' + run.path + '"]') })
    await expect(card).toContainText(toolName, slow)
    return card
  }
  async function approve(card: Awaited<ReturnType<typeof asked>>, visits: string[]) {
    await button(card, ko.approvals.decision.approve).click()
    await button(card, ko.approvals.submit).click()
    await expect.poll(() => daily.visits, slow).toEqual(visits)
  }

  try {
    const first = await runNow()
    const card = await asked(first, tool.name)
    expect(daily.visits).toEqual([])
    await captureResourcePage({ page, testInfo, state: 'schedule-waiting', evidence: card })
    await approve(card, ['/weather'])
    await approve(await asked(first, daily.rates.name), ['/weather', '/rates'])
    await page.goto(first.path)
    await expect(page.getByText('날씨와 환율 조회를 마쳤습니다.', { exact: true })).toBeVisible(
      slow,
    )

    await page.goto('/settings/schedules')
    await button(row, ko.scheduleCenter.actions.edit).click(slow)
    const editor = page.getByRole('dialog')
    const skip = button(editor, labels.labels.approvalPolicyBlocked)
    await expect(button(editor, labels.labels.approvalPolicyInbox)).toHaveAttribute(
      'aria-pressed',
      'true',
    )
    await skip.click()
    const hint = editor.getByText(labels.labels.approvalPolicyHint)
    await captureResourcePage({ page, testInfo, state: 'schedule-policy', evidence: hint })
    await button(editor, labels.update).click()
    await expect(editor).toBeHidden(slow)

    const skipped = await runNow()
    await page.goto(skipped.path)
    await expect(unfinished).toBeVisible(slow)
    expect(await requests(skipped.id)).toBe(0)
    expect(daily.visits).toEqual(['/weather', '/rates'])
    await captureResourcePage({ page, testInfo, state: 'schedule-skipped', evidence: unfinished })

    await allowTool(page, url, tool)
    const allowed = await runNow()
    await page.goto(allowed.path)
    await expect(unfinished).toHaveCount(2, slow)
    expect(await requests(allowed.id)).toBe(0)
    expect(daily.visits).toEqual(['/weather', '/rates', '/weather'])
  } finally {
    await clearPolicy(request, url, tool, resources)
  }
})
