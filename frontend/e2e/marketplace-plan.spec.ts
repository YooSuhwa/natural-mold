import { randomUUID } from 'node:crypto'
import { z } from 'zod'
import { API_BASE, apiJson, apiPostJson, expect, loginApi, test } from './fixtures'
import { registerOrgMember } from './helpers/member-session'
import { scriptedModelId } from './helpers/scripted-model'

const id = z.object({ id: z.string() })
const installed = id.extend({ version_id: z.string(), install_status: z.literal('active') })

test('reviews and updates the same installed blueprint across desktop and mobile', async ({
  page,
  request,
  errors,
}) => {
  const csrf = await loginApi(request)
  const name = '설치 검토 ' + randomUUID().slice(0, 8)
  const agent = id.parse(
    await apiPostJson(request, API_BASE + '/api/agents', csrf, {
      name,
      model_id: await scriptedModelId(request),
      system_prompt: 'Organize notes.',
    }),
  )
  const item = id.parse(
    await apiPostJson(request, API_BASE + '/api/marketplace/items/from-agent/' + agent.id, csrf, {
      name,
      visibility: 'unlisted',
    }),
  )
  await registerOrgMember(page, request, csrf)
  const dialog = page.getByRole('dialog')
  const review = async () => {
    await dialog.getByRole('button', { name: '필요한 연결 확인' }).click()
    await expect(dialog.getByText(/root · 필수/)).toBeVisible()
    await dialog.getByRole('button', { name: '선택한 항목과 권한에 동의하고 계속' }).click()
  }
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.goto('/marketplace/' + item.id)
  await page.getByRole('button', { name: '설치', exact: true }).click()
  await review()
  await dialog.getByRole('button', { name: '다음', exact: true }).click()
  const first = page.waitForResponse(
    (r) => r.url().endsWith('/items/' + item.id + '/install') && r.request().method() === 'POST',
  )
  await dialog.getByRole('button', { name: '설치', exact: true }).click()
  const initial = installed.parse(await apiJson(await first, 'Install reviewed blueprint'))
  await dialog.getByRole('button', { name: '닫기', exact: true }).last().click()
  await apiJson(
    await request.put(API_BASE + '/api/agents/' + agent.id, {
      headers: csrf,
      data: { system_prompt: 'Organize and summarize notes.' },
    }),
    'Revise agent',
  )
  await apiPostJson(
    request,
    API_BASE + '/api/marketplace/items/' + item.id + '/versions/from-agent/' + agent.id,
    csrf,
    { release_notes: 'Summarize notes' },
  )
  await page.setViewportSize({ width: 360, height: 800 })
  await page.reload()
  await page.getByRole('button', { name: /^업데이트( 검토)?$/ }).click()
  await dialog.getByRole('button', { name: '확인', exact: true }).click()
  const second = page.waitForResponse(
    (r) =>
      r.url().endsWith('/installations/' + initial.id + '/update') &&
      r.request().method() === 'POST',
  )
  await review()
  const updated = installed.parse(await apiJson(await second, 'Update reviewed blueprint'))
  expect(updated.id).toBe(initial.id)
  expect(updated.version_id).not.toBe(initial.version_id)
  await expect(dialog).not.toBeVisible()
  expect(errors.network).toEqual([])
  expect(errors.console).toEqual([])
})
