export const options = { loggedOut: true }

export default async function ({ page, state, step, expect, context, locale, messages, example }) {
  await page.goto('/login')
  await expect(page.locator('html')).toHaveAttribute('lang', locale)
  await expect(page.locator('#login-email')).toBeVisible({ timeout: 60_000 })
  await step('login-page')

  await page.locator('#login-email').fill(state.USER_EMAIL)
  await page.locator('#login-password').fill('definitely-the-wrong-password')
  await page.getByRole('button', { name: messages.auth.login.submit, exact: true }).click()
  await expect(page.getByText(messages.auth.errors.invalidCredentials)).toBeVisible({ timeout: 15_000 })
  await expect(page).toHaveURL(/\/login(\?|$)/)
  await step('wrong-password-rejected')

  await page.locator('#login-password').fill(state.USER_PASSWORD)
  await page.getByRole('button', { name: messages.auth.login.submit, exact: true }).click()
  await page.waitForURL((url) => url.pathname === '/', { timeout: 30_000 })
  await expect(page.getByRole('heading', { name: messages.moldyHome.main, exact: true })).toBeVisible({ timeout: 30_000 })
  await step('main-home')
  const more = page.getByRole('main').getByRole('button', { name: messages.moldyHome.nav.more, exact: true })
  await more.click()
  await expect(more).toHaveAttribute('aria-expanded', 'true')
  const agents = page.getByRole('menu').getByRole('menuitem', { name: messages.moldyHome.agents, exact: true })
  await expect(agents).toHaveAttribute('href', '/agents')
  await agents.click()
  await page.waitForURL((url) => url.pathname === '/agents', { timeout: 30_000 })
  await expect(page.getByRole('heading', { name: messages.dashboard.greetingName.replace('{name}', state.USER_NAME) })).toBeVisible({ timeout: 30_000 })
  const organization = page.getByTestId('organization-switcher-current')
  await expect(organization.getByText(example.team, { exact: true })).toBeVisible({ timeout: 30_000 })
  await expect(organization.getByText(example.company, { exact: true })).toBeVisible()
  await step('dashboard')

  const me = await (await context.request.get(`${state.API_URL}/api/auth/me`)).json()
  const user = me.user ?? me
  expect(user.email).toBe(state.USER_EMAIL)
  expect(user.display_name).toBe(state.USER_NAME)
  return { email: user.email, displayName: user.display_name }
}
