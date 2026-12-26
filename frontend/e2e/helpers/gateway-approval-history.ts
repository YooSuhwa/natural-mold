import type { APIRequestContext, Page } from '@playwright/test'
import { z } from 'zod'
import { API_BASE, apiDeleteOk, apiGetJson, apiJson, apiPostJson, expect } from '../fixtures'
import { slow, test as base, type Chat, type Resources } from './gateway-approval'
import { localDirectory } from './gateway-approval-mcp'

export const brief = 'E2E_GATEWAY_BRIEF'
export const firstAnswer = '확인할 곳은 북쪽과 서쪽 지점입니다.'
export const finished = '두 지점의 자료를 모두 확인했습니다.'
export const fixtureValue = 'fixture-only-'
export type Directory = Awaited<ReturnType<typeof localDirectory>>

export const test = base.extend<{ directory: Directory }>({
  directory: async ({}, use) => {
    const directory = await localDirectory()
    try {
      await use(directory)
    } finally {
      await directory.close()
    }
  },
})

const message = z.object({
  role: z.string(),
  content: z.string(),
  branch_total: z.number().nullish(),
})

function visibleMessages<T extends z.infer<typeof message>>(messages: T[], expected: string[]) {
  const visible = messages.filter((m) => (m.role === 'user' || m.role === 'assistant') && m.content)
  expect(visible.map((m) => m.content)).toEqual(expected)
  for (const row of visible) expect(row.branch_total ?? null).toBeNull()
  return visible
}

export async function verifyHistory(
  page: Page,
  request: APIRequestContext,
  resources: Resources,
  chat: Chat,
  prompt: string,
  ...later: string[]
) {
  const expected = [brief, firstAnswer, prompt, ...later]
  const stored = await apiGetJson(request, chat.api + '/messages')
  expect(JSON.stringify(stored)).not.toContain(fixtureValue)
  const { messages } = z
    .object({
      messages: z.array(
        message.extend({
          id: z.string(),
          feedback: z.object({ rating: z.string() }).nullish(),
        }),
      ),
    })
    .parse(stored)
  const earlier = visibleMessages(messages, expected)[1]
  const body = page.locator('[data-moldy-message-role] [data-chat-quote-text]')
  await expect(body).toHaveText(expected, slow)

  const url = chat.api + '/share'
  const link = z
    .object({ share_token: z.string() })
    .parse(await apiPostJson(request, url, resources.csrf))
  const browser = page.context().browser()
  if (!browser) throw new Error('공유 대화를 볼 브라우저가 없습니다.')
  const guest = await browser.newContext({ storageState: { cookies: [], origins: [] } })
  try {
    const shared = await guest.newPage()
    await shared.goto(new URL('/shared/' + link.share_token, page.url()).href)
    const transcript = shared.locator('[data-slot="moldy-shared-transcript"]')
    for (const text of expected) await expect(transcript).toContainText(text, slow)
    if (!expected.includes(finished)) await expect(transcript).not.toContainText(finished)
    await expect(transcript).not.toContainText(
      /E2E_GATEWAY_LOOKUP|E2E_GATEWAY_INTERNAL|조사 완료|북쪽 자료를 정리하고 있습니다|fixture-only-/,
    )
    const response = await guest.request.get(
      API_BASE + '/api/shares/' + link.share_token + '/messages',
    )
    const share = z
      .object({ messages: z.array(message) })
      .parse(await apiJson(response, '공유 기록 확인'))
    visibleMessages(share.messages, expected)
  } finally {
    await guest.close()
    await apiDeleteOk(request, url, resources.csrf)
  }
  return earlier
}
