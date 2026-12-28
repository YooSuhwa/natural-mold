import type { APIRequestContext, Page } from '@playwright/test'
import { z } from 'zod'
import ko from '../../messages/ko.json'
import { API_BASE, apiGetJson, apiJson, expect } from '../fixtures'
import { button, slow, type Resources } from './gateway-approval'
import { detail, type Tool } from './gateway-approval-http'

export const p = ko.guardrails.toolPolicies
const policy = z.object({
  resource_key: z.string(),
  preapprove_tier3: z.boolean(),
  preapproval_stale: z.boolean(),
})
const policies = z.object({ policies: z.array(policy) })

export async function raiseTier(page: Page, tool: Tool) {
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

export async function editPolicy(page: Page, url: string, tool: Tool, enabled: boolean | 'stale') {
  const key = 'tool:' + tool.id
  const [listed] = await Promise.all([
    page.waitForResponse((r) => r.url() === url && r.request().method() === 'GET', slow),
    page.goto('/settings/company/guardrails'),
  ])
  const version = await listed.headerValue('etag')
  expect(version).toBeTruthy()
  const saved = policies
    .parse(await apiGetJson(page.request, url))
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

export async function allowTool(page: Page, url: string, tool: Tool) {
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

export async function clearPolicy(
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
