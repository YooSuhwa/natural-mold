import { describe, expect, it, vi } from 'vitest'
import { createResendInbox } from '../e2e/staging/resend-inbox'

describe('Resend account mail staging inbox', () => {
  const sender = 'noreply@send.example.com'
  const key = 'test-only-credential'

  it.each([
    { daily: 66, monthly: 2966, allowed: true },
    { daily: 67, monthly: 2966, allowed: false },
    { daily: 66, monthly: 2967, allowed: false },
  ])(
    'reserves four deliveries plus the customer allowance',
    async ({ daily, monthly, allowed }) => {
      const fetch = vi.fn(async () =>
        Response.json({
          emails: {
            daily: { used: daily, limit: 100 },
            monthly: { used: monthly, limit: 3000 },
          },
        }),
      )
      await expect(createResendInbox(key, sender, fetch).hasQuota(30)).resolves.toBe(allowed)
      const [url, options] = fetch.mock.calls[0]
      expect(url.href).toBe('https://api.resend.com/usage')
      expect(options.method).toBe('GET')
      expect(options.redirect).toBe('error')
    },
  )

  it('stops on an absent usage window even when the other window is unlimited', async () => {
    const fetch = vi.fn(async () => Response.json({ emails: { daily: { used: 1, limit: null } } }))
    await expect(createResendInbox(key, sender, fetch).hasQuota(30)).resolves.toBe(false)
  })

  it('reads only the matching recent message for the unique recipient', async () => {
    const recipient = 'account-mail-test@mailbox.resend.app'
    const requestedAt = new Date('2026-12-10T08:00:00.000Z')
    const subject = '[몰디] 가입 인증 코드'
    const matching = {
      id: 'matching-message',
      from: `Moldy <${sender}>`,
      to: [recipient],
      subject,
      created_at: '2026-12-10T08:00:02.000Z',
    }
    const fetch = vi
      .fn()
      .mockResolvedValueOnce(
        Response.json({
          data: [
            { ...matching, id: 'old', created_at: '2026-12-10T07:59:59.000Z' },
            { ...matching, id: 'different-sender', from: 'other@example.com' },
            { ...matching, id: 'different-subject', subject: 'Other' },
            { ...matching, id: 'different-recipient', to: ['different@mailbox.resend.app'] },
            matching,
          ],
        }),
      )
      .mockResolvedValueOnce(Response.json({ text: 'Test message body' }))

    await expect(
      createResendInbox(key, sender, fetch).receive(recipient, subject, requestedAt),
    ).resolves.toBe('Test message body')
    expect(fetch).toHaveBeenCalledTimes(2)
    const [listUrl, listOptions] = fetch.mock.calls[0]
    expect(listUrl.origin).toBe('https://api.resend.com')
    expect(listUrl.pathname).toBe('/emails/receiving')
    expect(listUrl.searchParams.get('to')).toBe(recipient)
    expect(listUrl.searchParams.get('start_date')).toBe(requestedAt.toISOString())
    expect(listOptions.headers.Authorization).toBe(`Bearer ${key}`)
    expect(fetch.mock.calls[1][0].pathname).toBe('/emails/receiving/matching-message')
  })
})
