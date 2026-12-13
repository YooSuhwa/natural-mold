import { E2E_USER_NAME, test, expect } from './fixtures'

const EMAIL = process.env.E2E_USER_EMAIL ?? process.env.E2E_EMAIL ?? 'playwright-e2e@moldy.dev'
const PASSWORD =
  process.env.E2E_USER_PASSWORD ?? process.env.E2E_PASSWORD ?? 'correct horse battery staple 42'

const LOGGED_OUT = { storageState: { cookies: [], origins: [] } }

test.describe('Auth — login', () => {
  test.skip(process.env.PW_SKIP_BACKEND === '1', 'Requires the FastAPI backend')
  test.use(LOGGED_OUT)

  test('rejects wrong credentials with an inline error and stays on /login', async ({ page }) => {
    await page.goto('/login')
    await page.locator('#login-email').fill(EMAIL)
    await page.locator('#login-password').fill('definitely-the-wrong-password')
    const denied = page.waitForResponse((r) => r.request().method() === 'POST' && new URL(r.url()).pathname === '/api/auth/login')
    await page.getByRole('button', { name: '로그인', exact: true }).click()

    expect((await denied).status()).toBe(401)
    await expect(page.getByText('이메일 또는 비밀번호가 올바르지 않습니다')).toBeVisible({timeout:15000})
    await expect(page).toHaveURL(/\/login(\?|$)/)
  })

  test('logs in the seeded user and lands on the authenticated dashboard', async ({ page }) => {
    await page.goto('/login')
    await page.locator('#login-email').fill(EMAIL)
    await page.locator('#login-password').fill(PASSWORD)
    await page.getByRole('button', { name: '로그인', exact: true }).click()

    await page.waitForURL((url) => url.pathname === '/')
    await expect(page.getByRole('button', { name: E2E_USER_NAME }).first()).toBeVisible()
  })
})

test.describe('Auth — signup', () => {
  test.skip(process.env.PW_SKIP_BACKEND === '1', 'Requires the FastAPI backend')
  test.use({ ...LOGGED_OUT, timezoneId: 'Asia/Seoul' })

  test('registers a new user and signs them straight in', async ({ page }) => {
    const email = `jiwoo.park+${Date.now()}@example.com`
    const displayName = '박지우'

    await page.goto('/register')
    await page.locator('#reg-display-name').fill(displayName)
    await page.locator('#reg-email').fill(email)
    await page.locator('#reg-password').fill('correct horse battery staple 42')
    await page.getByRole('checkbox').check()
    await page.getByRole('button', { name: '인증 코드 받기', exact: true }).click()

    await page.waitForURL((url) => url.pathname === '/')
    const onboarding = page.getByRole('dialog', { name: 'Moldy에 오신 것을 환영합니다' })
    await expect(onboarding).toBeVisible()
    await onboarding.getByRole('button', { name: '나중에', exact: true }).click()
    await expect(onboarding).toBeHidden()
    await expect(page.getByRole('button', { name: displayName }).first()).toBeVisible()
  })
})

test.describe('Auth — logout', () => {
  test.skip(process.env.PW_SKIP_BACKEND === '1', 'Requires the FastAPI backend')

  test.use(LOGGED_OUT)
  test('logs out from the user menu and returns to /login', async ({ page }) => {
    await page.goto('/login')
    await page.locator('#login-email').fill(EMAIL)
    await page.locator('#login-password').fill(PASSWORD)
    await page.getByRole('button', { name: '로그인', exact: true }).click()
    await page.waitForURL((url) => url.pathname === '/')
    await page.getByRole('button', { name: E2E_USER_NAME }).first().click()
    await page.getByRole('menuitem', { name: '로그아웃' }).click()

    await page.waitForURL(/\/login(\?|$)/)
    await expect(page.locator('#login-email')).toBeVisible()
  })
})
