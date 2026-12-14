import { randomUUID } from 'node:crypto'
import { expect, type Browser, type Locator, type Page } from '@playwright/test'

type Stage =
  | 'signup'
  | 'signup_email'
  | 'pre_reset_sessions'
  | 'reset_request'
  | 'reset_email'
  | 'password_change'
  | 'session_revocation'
  | 'new_login'

export const signupResendTimeoutMs = 65_000
const signupSubject = '[몰디] 가입 인증 코드'

interface JourneyOptions {
  browser: Browser
  baseURL: string
  apiBase: string
  email: string
  receivedMail: (recipient: string, subject: string, requestedAt: Date) => Promise<string>
  onStage?: (stage: Stage) => void
  checkLocalSignupInput?: boolean
}

function signupCode(message: string): string {
  const code = /^\d{6}$/m.exec(message)?.[0]
  if (!code) throw new Error('Missing signup code')
  return code
}

async function submitSignupCode(page: Page, code: string, status: number) {
  await page.getByLabel('이메일 인증 코드').fill(code)
  const result = page.waitForResponse(
    (response) =>
      new URL(response.url()).pathname === '/api/auth/register/confirm' &&
      response.request().method() === 'POST',
  )
  await page.getByRole('button', { name: '인증하고 가입하기' }).click()
  expect((await result).status()).toBe(status)
}

async function renewSignupCode(
  page: Page,
  email: string,
  initial: string,
  receivedMail: JourneyOptions['receivedMail'],
): Promise<string> {
  const resend = page.getByRole('button', { name: '다시 보내기', exact: true })
  const codeError = page.locator('form').getByRole('alert')
  await expect(resend).toBeDisabled()
  const wrongCode = (initial.startsWith('0') ? '1' : '0') + initial.slice(1)
  for (let attempt = 0; attempt < 5; attempt++) {
    await submitSignupCode(page, wrongCode, 422)
    await expect(codeError).toContainText('인증 코드가 맞지 않아요')
  }
  await submitSignupCode(page, initial, 409)
  await expect(codeError).toContainText('새 코드를 받아 주세요')

  await expect(resend).toBeEnabled({ timeout: signupResendTimeoutMs })
  const resentAt = new Date()
  await resend.click()
  const renewed = signupCode(await receivedMail(email, signupSubject, resentAt))
  expect(renewed !== initial).toBe(true)
  await expect(page.getByText(email, { exact: false })).toBeVisible()
  await submitSignupCode(page, initial, 422)
  await expect(codeError).toContainText('인증 코드가 맞지 않아요')
  return renewed
}

async function tabTo(page: Page, target: Locator) {
  await expect(target).toBeVisible()
  for (let remaining = 12; remaining > 0; remaining--) {
    if (await target.evaluate((element) => element === element.ownerDocument.activeElement)) return
    await page.keyboard.press('Tab')
  }
  await expect(target).toBeFocused()
}

async function login(page: Page, email: string, password: string) {
  await tabTo(page, page.locator('#login-email'))
  await page.keyboard.press('ControlOrMeta+a')
  await page.keyboard.type(email)
  await tabTo(page, page.locator('#login-password'))
  await page.keyboard.type(password)
  await page.keyboard.press('Enter')
  await page.waitForURL((url) => url.pathname === '/')
}

async function requestSignup(page: Page, email: string, password: string): Promise<Date> {
  await page.locator('#reg-display-name').fill('메일 확인 테스트')
  await page.locator('#reg-email').fill(email)
  await page.locator('#reg-password').fill(password)
  await page.getByRole('checkbox').check()
  const requestedAt = new Date()
  await page.getByRole('button', { name: '인증 코드 받기', exact: true }).click()
  await expect(page).toHaveURL(/\/register$/)
  await expect(page.getByRole('heading', { name: '이메일을 확인해 주세요' })).toBeVisible()
  await expect(page.getByText(email, { exact: false })).toBeVisible()
  return requestedAt
}

export async function verifyAccountMail({
  browser,
  baseURL,
  apiBase,
  email,
  receivedMail,
  onStage,
  checkLocalSignupInput = false,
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
    if (checkLocalSignupInput) {
      const typo = `typo-${email}`
      await requestSignup(signup, typo, oldPassword)
      await signup.reload()
      await expect(signup.getByText(typo, { exact: false })).toBeVisible()
      await signup.getByRole('button', { name: '이메일 주소 수정' }).click()
      await expect(signup.locator('#reg-email')).toHaveValue(typo)
    }
    const signupRequestedAt = await requestSignup(signup, email, oldPassword)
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
    const initialCode = signupCode(await receivedMail(email, signupSubject, signupRequestedAt))
    const codeField = signup.getByLabel('이메일 인증 코드')
    if (checkLocalSignupInput) {
      const code = await renewSignupCode(signup, email, initialCode, receivedMail)
      await first.grantPermissions(['clipboard-read', 'clipboard-write'], { origin: baseURL })
      try {
        for (const value of ['012345', code]) {
          await signup.evaluate((text) => navigator.clipboard.writeText(text), value)
          await codeField.press('ControlOrMeta+a')
          await codeField.press('ControlOrMeta+v')
          await expect(codeField).toHaveValue(value)
        }
      } finally {
        await signup.evaluate(() => navigator.clipboard.writeText(''))
      }
    } else {
      await codeField.fill(initialCode)
    }
    await signup.getByRole('button', { name: '인증하고 가입하기' }).click()
    await signup.waitForURL((url) => url.pathname === '/')

    onStage?.('pre_reset_sessions')
    const secondPage = await second.newPage()
    await secondPage.goto('/login')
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
    const waitForRecoveryForm = () =>
      resetPage.waitForURL(`${baseURL}/forgot-password`, {
        waitUntil: 'domcontentloaded',
        timeout: 15_000,
      })
    await resetPage.goto(`${baseURL}/login`)
    if (checkLocalSignupInput) {
      await resetPage.locator('#login-email').fill(email)
      await resetPage.getByRole('link', { name: '비밀번호 찾기' }).click()
      await waitForRecoveryForm()
      await expect(resetPage.getByLabel('가입한 이메일')).toHaveValue(email)
      await resetPage.reload()
      await expect(resetPage.getByLabel('가입한 이메일')).toHaveValue(email)
      await resetPage.getByRole('link', { name: '로그인으로 돌아가기' }).click()
      await expect(resetPage).toHaveURL(/\/login$/)
    }
    await tabTo(resetPage, resetPage.locator('#login-email'))
    await resetPage.keyboard.type(email)
    await tabTo(resetPage, resetPage.getByRole('link', { name: '비밀번호 찾기' }))
    await resetPage.keyboard.press('Enter')
    await waitForRecoveryForm()
    await expect(resetPage.getByRole('link', { name: '계정 복구 문의' })).toHaveAttribute(
      'href',
      'mailto:support@moldyai.com',
    )
    await expect(resetPage.getByText(/가입한 이메일과 겪고 있는 문제를/)).toBeVisible()
    await expect(resetPage.getByLabel('가입한 이메일')).toHaveValue(email)
    await tabTo(resetPage, resetPage.getByRole('button', { name: '재설정 링크 받기' }))
    const resetRequestedAt = new Date()
    await resetPage.keyboard.press('Enter')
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
    await tabTo(resetPage, resetPage.getByLabel('새 비밀번호', { exact: true }))
    await resetPage.keyboard.type(newPassword)
    await tabTo(resetPage, resetPage.getByRole('button', { name: '새 비밀번호 저장' }))
    await resetPage.keyboard.press('Enter')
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
    await tabTo(resetPage, resetPage.getByRole('link', { name: '새 비밀번호로 로그인' }))
    await resetPage.keyboard.press('Enter')
    await expect(resetPage).toHaveURL(/\/login$/)
    await login(resetPage, email, newPassword)
    expect(
      (await recovery.request.get(`${apiBase}/api/auth/me`, { maxRedirects: 0 })).status(),
    ).toBe(200)
  } finally {
    await Promise.all([first.close(), second.close(), recovery.close()])
  }
}
