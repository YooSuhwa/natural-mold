import { randomUUID } from 'node:crypto'
import { z } from 'zod'
import { API_BASE, apiDeleteOk, apiGetJson, apiPostJson, expect, loginApi, test } from './fixtures'
import { companyPolicyUrl, usePublishedWebProtection } from './helpers/company-guardrails'
import {
  clickAndWait,
  gateChoice,
  saveGate,
  settingsPath,
  waitForApp,
} from './helpers/gateway-controls'
import { scriptedModelId } from './helpers/scripted-model'

const resource = z.object({ id: z.uuid() })
const firing = resource.extend({
  status: z.string(),
  input_message: z.string(),
  reason_code: z.string().nullable(),
  conversation_id: z.uuid().nullable(),
  output_preview: z.string().nullable(),
})

test.describe('Scheduled input protection', () => {
  usePublishedWebProtection()

  test('blocks a late contact, masks it on retry and keeps the original schedule after turning protection off', async ({
    page,
  }) => {
    test.setTimeout(240_000)
    const request = page.request
    const headers = await loginApi(request)
    const post = (path: string, data: Record<string, unknown>) =>
      apiPostJson(request, API_BASE + path, headers, data)
    const gate = new URL(await companyPolicyUrl(request)).pathname + '/conversation-gate'
    const title = '주간 회의 연락처 ' + randomUUID().slice(0, 8)
    const address = 'schedule-team@example.invalid'
    const input = '주간 회의 안건, 진행 현황, 다음 일정. '.repeat(24) + '문의 ' + address
    const agent = resource.parse(
      await post('/api/agents', {
        name: '주간 회의 도우미',
        model_id: await scriptedModelId(request),
        system_prompt: '회의 안건을 정리합니다.',
        identity_mode: 'fixed',
      }),
    )
    const agentPath = '/api/agents/' + agent.id
    try {
      const trigger = resource.parse(
        await post(agentPath + '/triggers', {
          name: title,
          trigger_type: 'interval',
          schedule_config: { interval_minutes: 120 },
          conversation_policy: 'new_per_run',
          input_message: input,
        }),
      )
      const path = '/api/triggers/' + trigger.id
      const row = page.getByRole('row').filter({ hasText: title })
      const history = page.getByRole('dialog', { name: '실행 이력' })
      const runNow = async () => {
        await page.goto('/settings/schedules')
        await expect(row).toContainText(address, waitForApp)
        const result = await clickAndWait(
          row.getByRole('button', { name: '즉시 실행' }),
          'POST',
          path + '/run-now',
        )
        const run = firing.parse(await result.json())
        await page.reload()
        await row.getByRole('button', { name: '실행 이력' }).click(waitForApp)
        await expect(history).toContainText(title, waitForApp)
        const persisted = z
          .array(firing)
          .parse(await apiGetJson(request, API_BASE + path + '/runs'))
        expect(persisted.find((entry) => entry.id === run.id)).toEqual(run)
        return run
      }

      await page.goto(settingsPath)
      await saveGate(page, gate, gateChoice(page, '개인정보를 감지했을 때', '전체 차단'))
      const refused = await runNow()
      expect(refused).toMatchObject({
        status: 'failed',
        reason_code: 'guardrail_blocked',
        output_preview: null,
        conversation_id: null,
      })
      expect(refused.input_message).not.toContain(address)
      await expect(history.getByText('실패', { exact: true })).toBeVisible(waitForApp)
      await expect(history.getByRole('link', { name: '결과 대화 열기' })).toHaveCount(0)

      await page.goto(settingsPath)
      await saveGate(page, gate, gateChoice(page, '개인정보를 감지했을 때', '해당 부분 가리기'))
      const masked = await runNow()
      expect(masked).toMatchObject({
        status: 'success',
        input_message: input.replace(address, '[이메일]'),
        conversation_id: expect.any(String),
      })
      await expect(history.getByText('성공', { exact: true })).toBeVisible(waitForApp)
      await history.getByRole('link', { name: '결과 대화 열기' }).click()
      await expect(page).toHaveURL(
        new RegExp('/conversations/' + masked.conversation_id + '$'),
        waitForApp,
      )
      const user = page.locator('[data-moldy-message-role="user"]')
      const answer = page.locator('[data-moldy-message-role="assistant"]')
      await expect(user).toContainText('문의 [이메일]', waitForApp)
      await expect(answer).toContainText('E2E scripted document model is ready.', waitForApp)
      await page.reload()
      await expect(user).toContainText('문의 [이메일]', waitForApp)
      await expect(user).not.toContainText(address)

      await page.goto(settingsPath)
      await saveGate(page, gate, gateChoice(page, '진입 검사', '사용 안 함'))
      const restored = await runNow()
      expect(restored).toMatchObject({ status: 'success', input_message: input })
      expect(restored.conversation_id).not.toBe(masked.conversation_id)
      const runs = z.array(firing).parse(await apiGetJson(request, API_BASE + path + '/runs'))
      expect(runs.find((entry) => entry.id === masked.id)).toEqual(masked)
      expect(runs.find((entry) => entry.id === refused.id)).toEqual(refused)
      const previous = await apiGetJson(
        request,
        API_BASE + '/api/conversations/' + masked.conversation_id + '/messages',
      )
      expect(JSON.stringify(previous)).toContain('문의 [이메일]')
      expect(JSON.stringify(previous)).not.toContain(address)
    } finally {
      await apiDeleteOk(request, API_BASE + agentPath, headers)
    }
  })
})
