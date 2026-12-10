import { setTimeout as delay } from 'node:timers/promises'

interface Message {
  id: string
  from: string
  to: string[]
  subject: string
  created_at: string
}

interface UsageWindow {
  used: number
  limit: number | null
}

function withinQuota(window: UsageWindow | undefined, reserve: number): boolean {
  return (
    !!window &&
    Number.isSafeInteger(window.used) &&
    window.used >= 0 &&
    (window.limit === null ||
      (Number.isSafeInteger(window.limit) && window.limit - window.used >= reserve + 4))
  )
}

export function createResendInbox(key: string, from: string, request: typeof fetch = fetch) {
  async function read(path: string): Promise<Response | null> {
    return request(new URL(path, 'https://api.resend.com'), {
      method: 'GET',
      headers: { Authorization: `Bearer ${key}` },
      redirect: 'error',
      signal: AbortSignal.timeout(8000),
    }).catch(() => null)
  }

  return {
    async hasQuota(reserve: number): Promise<boolean> {
      const response = await read('/usage')
      if (!response?.ok) return false
      const usage: { emails?: { daily?: UsageWindow; monthly?: UsageWindow } } =
        await response.json()
      return (
        withinQuota(usage.emails?.daily, reserve) && withinQuota(usage.emails?.monthly, reserve)
      )
    },

    async receive(recipient: string, subject: string, requestedAt: Date): Promise<string> {
      const since = requestedAt.toISOString()
      const query = new URLSearchParams({ to: recipient, start_date: since })
      const deadline = Date.now() + 60_000
      while (Date.now() < deadline) {
        const page = await read(`/emails/receiving?${query}`)
        if (page?.ok) {
          const { data }: { data: Message[] } = await page.json()
          const match = data.find((message) => {
            const address = /<([^<>]+)>$/.exec(message.from.trim())?.[1] ?? message.from.trim()
            return (
              message.subject === subject &&
              address.toLowerCase() === from &&
              message.to.includes(recipient) &&
              Date.parse(message.created_at) >= requestedAt.getTime()
            )
          })
          if (match && /^[a-zA-Z0-9_-]+$/.test(match.id)) {
            const detail = await read(`/emails/receiving/${match.id}`)
            if (detail?.ok) {
              const { text }: { text?: string } = await detail.json()
              if (typeof text !== 'string' || !text.trim()) throw new Error('inbox_message_empty')
              return text
            }
            if (detail && detail.status !== 429 && detail.status < 500) {
              throw new Error('inbox_read_failed')
            }
          }
        } else if (page && page.status !== 429 && page.status < 500) {
          throw new Error('inbox_list_failed')
        }
        await delay(2000)
      }
      throw new Error('inbox_message_timeout')
    },
  }
}
