import { randomUUID } from 'node:crypto'
import { expect, type Browser, type Page } from '@playwright/test'

type Stage =
  | 'signup'
  | 'signup_email'
  | 'pre_reset_sessions'
  | 'reset_request'
  | 'reset_email'
  | 'password_change'
  | 'session_revocation'
  | 'new_login'

interface JourneyOptions {
  browser: Browser
  baseURL: string
  apiBase: string
  email: string
  receivedMail: (recipient: string, subject: string, requestedAt: Date) => Promise<string>
  onStage?: (stage: Stage) => void
}

async function login(page: Page, email: string, password: string) {
  await page.goto('/login')
  await page.locator('#login-email').fill(email)
  await page.locator('#login-password').fill(password)
  await page.getByRole('button', { name: '로그인', exact: true }).click()
  await page.waitForURL((url) => url.pathname === '/')
}

export async function verifyAccountMail({
  browser,
  baseURL,
  apiBase,
  email,
  receivedMail,
  onStage,
}: JourneyOptions) {
  const oldPassword = `Password ${randomUUID()}`
  const newPassword = `New password ${randomUUID()}`
  const publicContext = { baseURL, storageState: { cookies: [], origins: [] } }
  const first = await browser.newContext(publicContext)
  const second = await browser.newContext(publicContext)
  const recovery = await browser.newContext(publicContext)
  try {
    onStage?.('signup')
    const signup = await first.newPage()
    await signup.goto(`${baseURL}/register`)
    await signup.locator('#reg-display-name').fill('메일 확인 테스트')
    await signup.locator('#reg-email').fill(email)
    await signup.locator('#reg-password').fill(oldPassword)
    await signup.getByRole('checkbox').check()
    const signupRequestedAt = new Date()
    await signup.getByRole('button', { name: '인증 코드 받기', exact: true }).click()
    await expect(signup).toHaveURL(/\/register$/)
    await expect(signup.getByRole('heading', { name: '이메일을 확인해 주세요' })).toBeVisible()
    expect((await first.request.get(`${apiBase}/api/auth/me`, { maxRedirects: 0 })).status()).toBe(
      401,
    )
    expect(
      (
        await second.request.post(`${apiBase}/api/auth/login`, {
          maxRedirects: 0,
          data: { email, password: oldPassword },
        })
      ).status(),
    ).toBe(401)

    onStage?.('signup_email')
    const verification = await receivedMail(email, '[몰디] 가입 인증 코드', signupRequestedAt)
    const code = /^\d{6}$/m.exec(verification)?.[0]
    if (!code) throw new Error('Missing signup code')
    await signup.getByLabel('이메일 인증 코드').fill(code)
    await signup.getByRole('button', { name: '인증하고 가입하기' }).click()
    await signup.waitForURL((url) => url.pathname === '/')

    onStage?.('pre_reset_sessions')
    const secondPage = await second.newPage()
    await login(secondPage, email, oldPassword)

    for (const context of [first, second]) {
      expect(
        (await context.request.get(`${apiBase}/api/auth/me`, { maxRedirects: 0 })).status(),
      ).toBe(200)
      expect(
        (await context.request.post(`${apiBase}/api/auth/refresh`, { maxRedirects: 0 })).status(),
      ).toBe(200)
    }
    const firstTokens = await first.cookies()
    const bearer = firstTokens.find((cookie) => cookie.name === 'moldy_at')?.value
    if (!bearer) throw new Error('Missing pre-reset access cookie')
    const noCookieBearer = await recovery.request.get(`${apiBase}/api/auth/me`, {
      maxRedirects: 0,
      headers: { Authorization: `Bearer ${bearer}` },
    })
    expect(noCookieBearer.status()).toBe(200)

    onStage?.('reset_request')
    const resetPage = await recovery.newPage()
    await resetPage.goto(`${baseURL}/login`)
    await resetPage.locator('#login-email').fill(email)
    await resetPage.getByRole('link', { name: '비밀번호 찾기' }).click()
    await expect(resetPage).toHaveURL(/\/forgot-password$/)
    await expect(resetPage.getByRole('link', { name: '계정 복구 문의' })).toHaveAttribute(
      'href',
      'mailto:support@moldyai.com',
    )
    await expect(resetPage.getByText(/가입한 이메일과 겪고 있는 문제를/)).toBeVisible()
    await expect(resetPage.getByLabel('가입한 이메일')).toHaveValue(email)
    const resetRequestedAt = new Date()
    await resetPage.getByRole('button', { name: '재설정 링크 받기' }).click()
    await expect(resetPage.getByRole('status')).toContainText('재설정이 가능한 계정이면')

    onStage?.('reset_email')
    const resetMail = await receivedMail(email, '[몰디] 비밀번호 재설정', resetRequestedAt)
    const link = resetMail
      .split(/\s+/)
      .find((part) => part.startsWith(`${baseURL}/reset-password#`))
    if (!link) throw new Error('Missing reset link with the public origin')
    onStage?.('password_change')
    await resetPage.goto(link)
    await expect(resetPage.getByLabel('새 비밀번호', { exact: true })).toBeVisible()
    expect(new URL(resetPage.url()).hash).toBe('')
    await resetPage.getByLabel('새 비밀번호', { exact: true }).fill(newPassword)
    await resetPage.getByRole('button', { name: '새 비밀번호 저장' }).click()
    await expect(resetPage.getByRole('status')).toContainText('비밀번호를 바꿨습니다')

    onStage?.('session_revocation')
    for (const context of [first, second]) {
      expect(
        (await context.request.get(`${apiBase}/api/auth/me`, { maxRedirects: 0 })).status(),
      ).toBe(401)
      expect(
        (await context.request.post(`${apiBase}/api/auth/refresh`, { maxRedirects: 0 })).status(),
      ).toBe(401)
    }
    expect(
      (
        await recovery.request.get(`${apiBase}/api/auth/me`, {
          maxRedirects: 0,
          headers: { Authorization: `Bearer ${bearer}` },
        })
      ).status(),
    ).toBe(401)
    expect(
      (
        await recovery.request.post(`${apiBase}/api/auth/login`, {
          maxRedirects: 0,
          data: { email, password: oldPassword },
        })
      ).status(),
    ).toBe(401)
    expect(
      (
        await recovery.request.post(`${apiBase}/api/auth/password-reset/confirm`, {
          maxRedirects: 0,
          data: { token: new URL(link).hash.slice(1), password: newPassword },
        })
      ).status(),
    ).toBe(409)
    onStage?.('new_login')
    await resetPage.getByRole('link', { name: '새 비밀번호로 로그인' }).click()
    await login(resetPage, email, newPassword)
    expect(
      (await recovery.request.get(`${apiBase}/api/auth/me`, { maxRedirects: 0 })).status(),
    ).toBe(200)
  } finally {
    await Promise.all([first.close(), second.close(), recovery.close()])
  }
}
