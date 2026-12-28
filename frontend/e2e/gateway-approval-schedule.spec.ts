import { z } from 'zod'
import ko from '../messages/ko.json'
import { API_BASE, apiGetJson, apiJson, apiPostJson, expect } from './fixtures'
import { companyPolicyUrl } from './helpers/company-guardrails'
import { captureResourcePage } from './helpers/capture-resource-page'
import { button, slow } from './helpers/gateway-approval'
import { callNames, test } from './helpers/gateway-approval-http'
import { allowTool, clearPolicy, raiseTier } from './helpers/gateway-approval-policy'

const resource = z.object({ id: z.string().uuid() })
const firing = resource.extend({ conversation_id: z.string().uuid() })
const waiting = z.object({ items: z.array(z.object({ conversation_id: z.string().nullable() })) })

test('예약 실행은 미리 허용하지 않은 3등급 도구를 건너뛰고 허용한 뒤에는 2등급만 승인함에서 묻는다', async ({
  page,
  request,
  resources,
  daily,
}, testInfo) => {
  test.setTimeout(270_000)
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
  const inbox = async (conversation: string) =>
    waiting
      .parse(await apiGetJson(request, API_BASE + '/api/approvals?status=pending'))
      .items.filter((item) => item.conversation_id === conversation)
  async function runNow() {
    await page.goto('/settings/schedules')
    const row = page.getByRole('row').filter({ hasText: name })
    const [started] = await Promise.all([
      page.waitForResponse(
        (r) =>
          r.url() === API_BASE + '/api/triggers/' + trigger.id + '/run-now' &&
          r.request().method() === 'POST',
        slow,
      ),
      button(row, ko.scheduleCenter.actions.runNow).click(slow),
    ])
    const run = firing.parse(await apiJson(started, '예약 즉시 실행'))
    await page.goto('/agents/' + agent.id + '/conversations/' + run.conversation_id)
    return run.conversation_id
  }
  try {
    const refused = await runNow()
    const unfinished = page.getByText('요청한 조회를 마치지 못했습니다.', { exact: true })
    await expect(unfinished).toBeVisible(slow)
    expect(daily.visits).toEqual([])
    expect(await inbox(refused)).toEqual([])
    await captureResourcePage({ page, testInfo, state: 'schedule-refused', evidence: unfinished })

    await allowTool(page, url, tool)
    const allowed = await runNow()
    await expect.poll(async () => (await inbox(allowed)).length, slow).toBe(1)
    expect(daily.visits).toEqual(['/weather'])
  } finally {
    await clearPolicy(request, url, tool, resources)
  }
})
