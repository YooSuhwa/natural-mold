import { test, expect } from './fixtures'
import type { APIRequestContext } from '@playwright/test'
import { companyPolicyUrl, usePublishedWebProtection } from './helpers/company-guardrails'
import { isSeededScriptedModel } from './helpers/scripted-model'

const API =
  process.env.E2E_API_BASE_URL ?? `http://localhost:${process.env.E2E_BACKEND_PORT ?? '8001'}`
const FRONTEND =
  process.env.E2E_BASE_URL ?? `http://localhost:${process.env.E2E_FRONTEND_PORT ?? '3000'}`
const EMAIL = process.env.E2E_USER_EMAIL ?? process.env.E2E_EMAIL ?? 'playwright-e2e@moldy.dev'
const PASSWORD =
  process.env.E2E_USER_PASSWORD ?? process.env.E2E_PASSWORD ?? 'correct horse battery staple 42'

async function login(request: APIRequestContext): Promise<Record<string, string>> {
  const res = await request.post(`${API}/api/auth/login`, {
    data: { email: EMAIL, password: PASSWORD },
  })
  expect(res.ok()).toBeTruthy()
  return { 'X-CSRF-Token': (await res.json()).csrf_token as string }
}

test.describe('Public share link', () => {
  test.skip(process.env.PW_SKIP_BACKEND === '1', 'Requires the FastAPI backend')

  let csrf: Record<string, string>
  let agentId: string
  let conversationId: string

  usePublishedWebProtection()

  test.beforeAll(async ({ request }) => {
    csrf = await login(request)
    const models = (await (await request.get(`${API}/api/models`)).json()) as {
      id: string
      provider: string
    }[]
    const scripted = models.find(isSeededScriptedModel)
    if (!scripted) throw new Error('e2e_scripted model should be seeded')
    const agent = (await (
      await request.post(`${API}/api/agents`, {
        headers: csrf,
        data: { name: '회의 기록 도우미', system_prompt: 'x', model_id: scripted.id },
      })
    ).json()) as { id: string }
    agentId = agent.id
    const conv = (await (
      await request.post(`${API}/api/agents/${agentId}/conversations`, {
        headers: csrf,
        data: { title: '제품 기획 회의' },
      })
    ).json()) as { id: string }
    conversationId = conv.id
  })

  test.afterAll(async ({ request }) => {
    if (agentId) await request.delete(`${API}/api/agents/${agentId}`, { headers: csrf })
  })

  test('publishes a conversation and serves it read-only to a logged-out visitor', async ({
    page,
    request,
    browser,
  }) => {
    test.setTimeout(90_000)
    const reqCsrf = await login(request)
    const gate = await request.get(`${await companyPolicyUrl(request)}/conversation-gate`)
    expect(gate.status()).toBe(200)
    expect(await gate.json()).toMatchObject({
      configured: {
        web_mode: 'enforce',
        on_detection: 'redact',
        required_detector: 'common',
        prohibit_original: true,
      },
      effective: {
        web_ingress: 'enforce',
        web_output: 'enforce',
        room_ingress: 'enforce',
        room_output: 'enforce',
      },
    })
    const message = 'E2E shared message'
    const email = 'share-default@example.com'
    const phone = '010-1234-5678'

    await page.goto(`/agents/${agentId}/conversations/${conversationId}`)
    await page.getByPlaceholder('메시지 입력...').fill(`${message} ${email} ${phone}`)
    await page.getByRole('button', { name: /전송/ }).click()
    await expect(page.getByText(message)).toBeVisible()
    await expect
      .poll(
        async () => {
          const data = (await (
            await request.get(`${API}/api/conversations/${conversationId}/messages`)
          ).json()) as { messages?: { role: string; content: string }[] }
          return (data.messages ?? []).filter((m) => m.role === 'assistant' && m.content).length
        },
        { timeout: 60_000, intervals: [1500] },
      )
      .toBeGreaterThan(0)

    const history = await request.get(`${API}/api/conversations/${conversationId}/messages`)
    expect(history.status()).toBe(200)
    const stored = await history.text()
    expect(stored).toContain(message)
    expect(stored).toContain('[이메일]')
    expect(stored).not.toContain(email)
    expect(stored).not.toContain(phone)
    await page.reload()
    await expect(page.getByText(message)).toBeVisible()
    await expect(page.getByText(email)).toHaveCount(0)
    await expect(page.getByText(phone)).toHaveCount(0)

    const shareRes = await request.post(`${API}/api/conversations/${conversationId}/share`, {
      headers: reqCsrf,
    })
    const shareBody = await shareRes.text()
    expect(shareRes.ok(), `share create ${shareRes.status()}: ${shareBody}`).toBeTruthy()
    const shareToken = (JSON.parse(shareBody) as { share_token: string }).share_token
    expect(shareToken).toBeTruthy()

    const anon = await browser.newContext({ storageState: { cookies: [], origins: [] } })
    try {
      const pub = await anon.newPage()
      const ownerChatRequests: string[] = []
      pub.on('request', (outgoing) => {
        const path = new URL(outgoing.url()).pathname
        if (/^\/api\/(conversations|builder)\/|\/assistant\/message|\/conversations\/start/.test(path)) {
          ownerChatRequests.push(`${outgoing.method()} ${path}`)
        }
      })
      await pub.goto(`${FRONTEND}/shared/${shareToken}`)
      const transcript = pub.locator('[data-slot="moldy-shared-transcript"]')
      await expect(transcript.getByText(message)).toBeVisible({ timeout: 15_000 })
      await expect(transcript).toContainText('[이메일]')
      await expect(transcript).not.toContainText(email)
      await expect(transcript).not.toContainText(phone)
      await expect(pub.getByRole('textbox')).toHaveCount(0)
      expect(ownerChatRequests).toEqual([])
    } finally {
      await anon.close()
    }

    const revoke = await request.delete(`${API}/api/conversations/${conversationId}/share`, {
      headers: reqCsrf,
    })
    expect(revoke.ok()).toBeTruthy()
    const gone = await request.get(`${API}/api/shares/${shareToken}`)
    expect(gone.status()).toBe(404)
  })
})
