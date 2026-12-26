import type { Page } from '@playwright/test'
import { z } from 'zod'
import { API_BASE, apiGetJson, expect } from '../fixtures'
import { clickAndWait, waitForApp } from './gateway-controls'

export const credential = z.object({
  id: z.uuid(),
  name: z.string(),
  updated_at: z.string(),
  expires_on: z.string().nullable(),
})
export const personal = {
  scope: 'personal',
  path: '/api/credentials',
  url: '/settings/credentials',
} as const
export type CredentialScope = {
  scope: 'personal' | 'system' | 'company'
  path: string
  url: string
}
export type SavedKey = z.infer<typeof credential> & CredentialScope

export function daysFromToday(days: number) {
  return new Date(Date.now() + days * 86400000).toISOString().slice(0, 10)
}

export async function openKey(page: Page, key: SavedKey) {
  await page.goto(key.url)
  const panel =
    key.scope === 'system'
      ? page.getByRole('listitem').filter({ hasText: key.name })
      : page.getByRole('dialog')
  if (key.scope !== 'system') {
    const name = key.scope === 'company' ? key.name + ' 수정' : key.name
    await page.getByRole('button', { name }).click(waitForApp)
  }
  const field = panel.getByLabel('키 만료일(선택)', { exact: true })
  await expect(field).toBeEnabled(waitForApp)
  await expect(field).toHaveValue(key.expires_on ?? '')
  const submit = panel.getByRole('button', {
    name: key.scope === 'company' ? '저장' : '만료일 저장',
    exact: true,
  })
  const change = async (date: string | null, status = 200) => {
    if (date) await field.fill(date)
    else await panel.getByRole('button', { name: '날짜 지우기' }).click()
    await expect(field).toHaveValue(date ?? '')
    const response = await clickAndWait(submit, 'PATCH', key.path + '/' + key.id, status)
    expect(await response.request().headerValue('if-match')).toBe(
      '"' + key.updated_at.replace(/Z$/, '+00:00') + '"',
    )
    return response
  }
  const save = async (date: string | null) => {
    const response = await change(date)
    const updated = credential.parse(await response.json())
    expect(updated).toMatchObject({ id: key.id, name: key.name, expires_on: date })
    expect(updated.updated_at).not.toBe(key.updated_at)
    const utc = updated.updated_at.replace(/(?:Z|[+]00:00)$/, '')
    expect(await response.headerValue('etag')).toBe('"' + utc + '+00:00"')
    await expect(submit).toBeHidden(waitForApp)
    const list = z.array(credential).parse(await apiGetJson(page.request, API_BASE + key.path))
    expect(list.find((item) => item.id === key.id)).toEqual(updated)
    return { ...key, ...updated }
  }
  return { panel, field, save, change }
}
