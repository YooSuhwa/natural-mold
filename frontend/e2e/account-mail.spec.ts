import { randomUUID } from 'node:crypto'
import { expect, test } from '@playwright/test'
import { dismissWelcomeDialogs } from './fixtures'
import { signupResendTimeoutMs, verifyAccountMail } from './helpers/account-mail-journey'

type InboxMessage = {
  ID: string
  Created: string
  Subject: string
  From: { Address: string }
  To: { Address: string }[]
}

test.use({ trace: 'off', screenshot: 'off', video: 'off' })

const adminInbox = 'operator-mail@example.com'
const apiBase = process.env.E2E_API_BASE_URL ?? `http://localhost:${process.env.E2E_BACKEND_PORT ?? '8101'}`

async function receivedMail(
  recipient: string,
  subject: string,
  requestedAt: Date,
): Promise<string> {
  const inbox = process.env.E2E_ACCOUNT_INBOX
  if (!inbox || new URL(inbox).hostname !== '127.0.0.1') {
    throw new Error('The isolated test inbox was not provisioned.')
  }
  const requestedSecond = Math.floor(requestedAt.getTime() / 1000) * 1000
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
              Date.parse(message.Created) >= requestedSecond &&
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

test('verifies signup and resets the password from the inbox', async ({
  browser,
  page,
  baseURL,
}) => {
  const signupAndRecoveryMs = 120_000
  test.setTimeout(signupAndRecoveryMs + signupResendTimeoutMs)
  const started = Date.now()
  const email = `account-mail-${randomUUID()}@example.com`
  if (!baseURL) throw new Error('Missing local account test origin')

  await dismissWelcomeDialogs(page)
  await page.goto('/settings/system-credentials')
  const requestedAt = new Date()
  await page.getByRole('button', { name: '시험 메일 보내기' }).click()
  const testMessage = await receivedMail(adminInbox, '[몰디] 계정 메일 발송 설정 확인', requestedAt)
  const receipt = testMessage.trim().split('\n').at(-1) ?? ''
  if (!receipt) throw new Error('Missing test confirmation value')
  await page.getByLabel('시험 메일에 나온 확인값').fill(receipt)
  await page.getByRole('button', { name: '이 설정 사용하기' }).click()
  await expect(page.getByText('시험 수신 확인 완료')).toBeVisible()

  await verifyAccountMail({
    browser,
    baseURL,
    apiBase,
    email,
    receivedMail,
    checkLocalSignupInput: true,
    onStage: (stage) => console.info(`Account mail stage ${stage} at ${Date.now() - started}ms`),
  })
})
