import type { Locator, Page } from '@playwright/test'
import { expect } from '../fixtures'

export const waitForApp = { timeout: 60_000 }

export function requireScriptedInstallation() {
  if (!process.env.MOLDY_TEST_RUN_ROOT || process.env.E2E_LANE !== 'scripted') {
    throw new Error('Gateway controls need the isolated scripted installation')
  }
}

export async function clickAndWait(
  button: Locator,
  method: 'POST' | 'PUT' | 'PATCH' | 'DELETE',
  path: string,
  status = 200,
) {
  const [response] = await Promise.all([
    button
      .page()
      .waitForResponse(
        (candidate) =>
          candidate.request().method() === method && new URL(candidate.url()).pathname === path,
        waitForApp,
      ),
    button.click(waitForApp),
  ])
  expect(response.status(), method + ' ' + path).toBe(status)
  expect(Boolean(await response.request().headerValue('x-csrf-token'))).toBe(true)
  return response
}

export const settingsPath = '/settings/company/guardrails'

export function gateChoice(page: Page, group: string, name: string) {
  return page
    .getByRole('group', { name: group, exact: true })
    .getByRole('button', { name, exact: true })
}

export async function saveGate(page: Page, path: string, choice: Locator) {
  await choice.click(waitForApp)
  await expect(choice).toHaveAttribute('aria-pressed', 'true')
  const save = page.getByRole('button', { name: '채팅 보호 설정 저장', exact: true })
  const response = await clickAndWait(save, 'PUT', path)
  expect(await response.request().headerValue('if-match')).toBeTruthy()
  await expect(save).toBeDisabled(waitForApp)
  await page.reload()
  await expect(choice).toHaveAttribute('aria-pressed', 'true', waitForApp)
}
