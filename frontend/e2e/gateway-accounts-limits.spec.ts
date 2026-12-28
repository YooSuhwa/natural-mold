import { z } from 'zod'

import { API_BASE, apiDeleteOk, apiJson, apiPostJson, expect, loginApi, test } from './fixtures'
import { companyPolicyUrl } from './helpers/company-guardrails'
import {
  button,
  clickForResponse,
  openTool,
  resource,
  slow,
  startDesk,
} from './helpers/gateway-accounts'

const stopPath = '/api/emergency-stops'
const complete = { success: true, result: { body: { desk: '공용 자료실' } } }

test('enforce and clear a per-tool limit, stop only that tool, then release it in the inbox', async ({
  page,
  request,
  errors,
}) => {
  test.setTimeout(240_000)
  const csrf = await loginApi(request)
  const policies = (await companyPolicyUrl(request)) + '/tool-policies'
  const desk = await startDesk()
  const tools: string[] = []
  let policyKey: string | undefined
  let release: string | undefined
  try {
    const tool = await desk.createTool(request, csrf)
    tools.push(tool.id)
    const other = await desk.createTool(request, csrf)
    tools.push(other.id)
    const key = 'tool:' + tool.id
    const path = new URL(policies).pathname + '/' + key
    const editor = page.locator('[data-tool-policy-editor="' + key + '"]')
    const add = page.getByRole('combobox', { name: '정책 추가', exact: true })
    const edit = button(page, tool.name + ' 정책 편집')
    const rate = editor.getByRole('textbox', { name: '사용자별 분당 호출 한도' })
    const save = button(editor, '저장')
    async function saveRate() {
      const saved = await clickForResponse(page, save, 'PUT', path)
      expect(await saved.request().headerValue('if-match')).toBeTruthy()
      const result = await apiJson(saved, '도구별 호출 정책 저장')
      await expect(editor).toHaveCount(0, slow)
      return result
    }
    await page.goto('/settings/company/guardrails')
    await add.selectOption(key, slow)
    await expect(rate).toHaveValue('')
    await rate.fill('0')
    await expect(rate).toHaveAttribute('aria-invalid', 'true')
    await expect(save).toBeDisabled()
    await rate.fill('1')
    policyKey = key
    expect(await saveRate()).toMatchObject({
      policy: { resource_key: key, max_calls_per_minute: 1 },
    })
    await page.reload()
    await expect(page.getByRole('listitem').filter({ has: edit })).toContainText('분당 1회', slow)
    const panel = await openTool(page, tool)
    const firstMinute = Math.floor(Date.now() / 60_000)
    expect(await panel.run()).toMatchObject(complete)
    await expect(panel.result).toContainText('공용 자료실', slow)
    const beforeDenial = [...desk.visits]
    let next = await panel.run()
    if (z.object({ success: z.literal(true) }).safeParse(next).success) {
      expect(
        Math.floor(Date.now() / 60_000),
        '두 호출 사이에 분이 바뀌어야 합니다.',
      ).toBeGreaterThan(firstMinute)
      expect(next).toMatchObject(complete)
      beforeDenial.push('공용 자료실')
      next = await panel.run()
    }
    const limit = '분당 호출 한도에 도달했습니다'
    expect(next).toMatchObject({ success: false, error: expect.stringContaining(limit) })
    await expect(panel.result).toContainText(limit, slow)
    expect(desk.visits).toEqual(beforeDenial)
    await page.goto('/settings/company/guardrails')
    await edit.click(slow)
    await expect(rate).toHaveValue('1')
    await rate.clear()
    expect(await saveRate()).toMatchObject({ policy: null })
    policyKey = undefined
    await expect(edit).toHaveCount(0, slow)
    const available = await openTool(page, tool)
    expect(await available.run()).toMatchObject(complete)
    await expect(available.result).toContainText('공용 자료실', slow)

    await page.goto('/settings/company/guardrails')
    await add.selectOption(key, slow)
    await expect(rate).toHaveValue('')
    await editor.getByRole('button', { name: /긴급 중지$/ }).click()
    const dialog = page.getByRole('dialog')
    const confirm = button(dialog, '지금 중지')
    await expect(confirm).toBeDisabled()
    const reason = tool.name + ' 점검 중'
    await dialog.getByRole('textbox', { name: '중지 사유' }).fill(reason)
    const stop = await clickForResponse(page, confirm, 'POST', stopPath)
    const blocked = await apiJson(stop, '도구 긴급 중지')
    release = stopPath + '/' + resource.parse(blocked).id + '/release'
    expect(await stop.request().headerValue('if-match')).toBeTruthy()
    expect(blocked).toMatchObject({
      scope_type: 'tool',
      resource_key: key,
      status: 'active',
      reason,
    })
    await expect(dialog).toHaveCount(0, slow)
    const stopped = await openTool(page, tool)
    const previous = [...desk.visits]
    const notice = '긴급 중지 상태라서 요청을 보내지 않았습니다.'
    expect(await stopped.run()).toMatchObject({ success: false, error: notice })
    await expect(stopped.result).toContainText(notice, slow)
    expect(desk.visits).toEqual(previous)
    const unaffected = await openTool(page, other)
    expect(await unaffected.run()).toMatchObject(complete)
    await expect(unaffected.result).toContainText('공용 자료실', slow)

    await page.goto('/approvals?tab=stops')
    const record = page.getByRole('listitem').filter({ hasText: reason })
    await button(record, '해제').click(slow)
    const resume = button(dialog, '해제')
    await expect(resume).toBeDisabled()
    const releaseReason = '자료실 점검을 마쳤습니다.'
    await dialog.getByRole('textbox').fill(releaseReason)
    const resumed = await clickForResponse(page, resume, 'POST', release)
    expect(await apiJson(resumed, '도구 긴급 중지 해제')).toMatchObject({
      resource_key: key,
      status: 'released',
      release_reason: releaseReason,
    })
    release = undefined
    await expect(record).toHaveCount(0, slow)
    const restored = await openTool(page, tool)
    expect(await restored.run()).toMatchObject(complete)
    await expect(restored.result).toContainText('공용 자료실', slow)
    expect(errors.console).toEqual([])
    expect(errors.network).toEqual([])
  } finally {
    await desk.close()
    if (release)
      await apiPostJson(request, API_BASE + release, csrf, { reason: '격리된 도구 시험 종료' })
    if (policyKey) {
      const latest = await request.get(policies)
      await apiJson(
        await request.put(policies + '/' + encodeURIComponent(policyKey), {
          headers: { ...csrf, 'If-Match': latest.headers().etag },
          data: {
            enabled: null,
            default_mode: null,
            allowed_modes: null,
            rule: null,
            max_calls_per_minute: null,
          },
        }),
        '시험용 도구의 한도 제거',
      )
    }
    for (const id of tools) await apiDeleteOk(request, API_BASE + '/api/tools/' + id, csrf)
  }
})
