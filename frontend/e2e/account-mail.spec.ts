import { randomUUID } from 'node:crypto'
import { expect, test, type Page } from '@playwright/test'
import { dismissWelcomeDialogs } from './fixtures'

type InboxMessage = {
  ID: string
  Subject: string
  From: { Address: string }
  To: { Address: string }[]
}

test.use({ trace: 'off', screenshot: 'off', video: 'off' })

const adminInbox = 'operator-mail@example.com'
const apiBase = `http://localhost:${process.env.E2E_BACKEND_PORT ?? '8101'}`

async function receivedMail(recipient: string, subject: string): Promise<string> {
  const inbox = process.env.E2E_ACCOUNT_INBOX
  if (!inbox || new URL(inbox).hostname !== '127.0.0.1') {
    throw new Error('The isolated test inbox was not provisioned.')
  }
  let messageId = ''
  await expect
    .poll(
      async () => {
        const response = await fetch(`${inbox}/api/v1/messages`)
        if (!response.ok) return false
        const { messages } = (await response.json()) as { messages: InboxMessage[] }
        messageId =
          messages.find(
            (message) =>
              message.Subject === subject &&
              message.From.Address === 'noreply@example.com' &&
              message.To.some((address) => address.Address === recipient),
          )?.ID ?? ''
        return Boolean(messageId)
      },
      { message: 'Expected a matching message in the isolated inbox', timeout: 15000 },
    )
    .toBe(true)
  const response = await fetch(`${inbox}/api/v1/message/${encodeURIComponent(messageId)}`)
  if (!response.ok) throw new Error('The isolated inbox could not read the message.')
  return ((await response.json()) as { Text: string }).Text
}

async function login(page: Page, email: string, password: string) {
  await page.goto('/login')
  await page.locator('#login-email').fill(email)
  await page.locator('#login-password').fill(password)
  await page.getByRole('button', { name: '로그인', exact: true }).click()
  await page.waitForURL((url) => url.pathname === '/')
}

test('verifies signup and resets the password from the inbox', async ({
  browser,
  page,
  baseURL,
}) => {
  test.setTimeout(90000)
  const email = `account-mail-${randomUUID()}@example.com`
  const oldPassword = `Password ${randomUUID()}`
  const newPassword = `New password ${randomUUID()}`

  await dismissWelcomeDialogs(page)
  await page.goto('/settings/system-credentials')
  await page.getByRole('button', { name: '시험 메일 보내기' }).click()
  const testMessage = await receivedMail(adminInbox, '[몰디] 계정 메일 발송 설정 확인')
  const receipt = testMessage.trim().split('\n').at(-1) ?? ''
  if (!receipt) throw new Error('Missing test confirmation value')
  await page.getByLabel('시험 메일에 나온 확인값').fill(receipt)
  await page.getByRole('button', { name: '이 설정 사용하기' }).click()
  await expect(page.getByText('시험 수신 확인 완료')).toBeVisible()

  const publicContext = { baseURL, storageState: { cookies: [], origins: [] } }
  const first = await browser.newContext(publicContext)
  const second = await browser.newContext(publicContext)
  const recovery = await browser.newContext(publicContext)
  try {
    const signup = await first.newPage()
    await signup.goto(`${baseURL}/register`)
    await signup.locator('#reg-display-name').fill('메일 확인 테스트')
    await signup.locator('#reg-email').fill(email)
    await signup.locator('#reg-password').fill(oldPassword)
    await signup.getByRole('checkbox').check()
    await signup.getByRole('button', { name: '인증 코드 받기', exact: true }).click()
    await expect(signup).toHaveURL(/\/register$/)
    await expect(signup.getByRole('heading', { name: '이메일을 확인해 주세요' })).toBeVisible()
    expect((await first.request.get(`${apiBase}/api/auth/me`)).status()).toBe(401)
    expect(
      (
        await second.request.post(`${apiBase}/api/auth/login`, {
          data: { email, password: oldPassword },
        })
      ).status(),
    ).toBe(401)

    const verification = await receivedMail(email, '[몰디] 가입 인증 코드')
    const code = /^\d{6}$/m.exec(verification)?.[0]
    if (!code) throw new Error('Missing signup code')
    await signup.getByLabel('이메일 인증 코드').fill(code)
    await signup.getByRole('button', { name: '인증하고 가입하기' }).click()
    await signup.waitForURL((url) => url.pathname === '/')

    const secondPage = await second.newPage()
    await login(secondPage, email, oldPassword)

    for (const context of [first, second]) {
      expect((await context.request.get(`${apiBase}/api/auth/me`)).status()).toBe(200)
      expect((await context.request.post(`${apiBase}/api/auth/refresh`)).status()).toBe(200)
    }
    const firstTokens = await first.cookies()
    const bearer = firstTokens.find((cookie) => cookie.name === 'moldy_at')?.value
    if (!bearer) throw new Error('Missing pre-reset access cookie')
    const noCookieBearer = await recovery.request.get(`${apiBase}/api/auth/me`, {
      headers: { Authorization: `Bearer ${bearer}` },
    })
    expect(noCookieBearer.status()).toBe(200)

    const resetPage = await recovery.newPage()
    await resetPage.goto(`${baseURL}/login`)
    await resetPage.locator('#login-email').fill(email)
    await resetPage.getByRole('link', { name: '비밀번호 찾기' }).click()
    await expect(resetPage).toHaveURL(/\/forgot-password$/)
    await expect(resetPage.getByRole('link', { name: '계정 복구 문의' })).toHaveAttribute(
      'href',
      'mailto:support@moldyai.com',
    )
    await expect(resetPage.getByLabel('가입한 이메일')).toHaveValue(email)
    await resetPage.getByRole('button', { name: '재설정 링크 받기' }).click()
    await expect(resetPage.getByRole('status')).toContainText('재설정이 가능한 계정이면')

    const resetMail = await receivedMail(email, '[몰디] 비밀번호 재설정')
    const link = resetMail
      .split(/\s+/)
      .find((part) => part.startsWith(`${baseURL}/reset-password#`))
    if (!link) throw new Error('Missing reset link with the public origin')
    await resetPage.goto(link)
    await expect(resetPage.getByLabel('새 비밀번호', { exact: true })).toBeVisible()
    expect(new URL(resetPage.url()).hash).toBe('')
    await resetPage.getByLabel('새 비밀번호', { exact: true }).fill(newPassword)
    await resetPage.getByRole('button', { name: '새 비밀번호 저장' }).click()
    await expect(resetPage.getByRole('status')).toContainText('비밀번호를 바꿨습니다')

    for (const context of [first, second]) {
      expect((await context.request.get(`${apiBase}/api/auth/me`)).status()).toBe(401)
      expect((await context.request.post(`${apiBase}/api/auth/refresh`)).status()).toBe(401)
    }
    expect(
      (
        await recovery.request.get(`${apiBase}/api/auth/me`, {
          headers: { Authorization: `Bearer ${bearer}` },
        })
      ).status(),
    ).toBe(401)
    expect(
      (
        await recovery.request.post(`${apiBase}/api/auth/login`, {
          data: { email, password: oldPassword },
        })
      ).status(),
    ).toBe(401)
    expect(
      (
        await recovery.request.post(`${apiBase}/api/auth/password-reset/confirm`, {
          data: { token: new URL(link).hash.slice(1), password: newPassword },
        })
      ).status(),
    ).toBe(409)
    await resetPage.getByRole('link', { name: '새 비밀번호로 로그인' }).click()
    await login(resetPage, email, newPassword)
    expect((await recovery.request.get(`${apiBase}/api/auth/me`)).status()).toBe(200)
  } finally {
    await Promise.all([first.close(), second.close(), recovery.close()])
  }
})
