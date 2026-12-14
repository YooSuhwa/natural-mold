import { test, expect } from './fixtures'
import type { APIRequestContext, Browser } from '@playwright/test'
import { isSeededScriptedModel } from './helpers/scripted-model'

const API =
  process.env.E2E_API_BASE_URL ?? `http://localhost:${process.env.E2E_BACKEND_PORT ?? '8001'}`
const FRONTEND =
  process.env.E2E_FRONTEND_BASE_URL ??
  process.env.E2E_BASE_URL ??
  `http://localhost:${process.env.E2E_FRONTEND_PORT ?? '3000'}`
const EMAIL = process.env.E2E_USER_EMAIL ?? process.env.E2E_EMAIL ?? 'playwright-e2e@moldy.dev'
const PASSWORD =
  process.env.E2E_USER_PASSWORD ?? process.env.E2E_PASSWORD ?? 'correct horse battery staple 42'

const PNG = Buffer.from(
  'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAAC0lEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==',
  'base64',
)

async function login(request: APIRequestContext): Promise<Record<string, string>> {
  const res = await request.post(`${API}/api/auth/login`, {
    data: { email: EMAIL, password: PASSWORD },
  })
  expect(res.ok()).toBeTruthy()
  return { 'X-CSRF-Token': (await res.json()).csrf_token as string }
}

async function csrfHeader(request: APIRequestContext): Promise<Record<string, string>> {
  const { cookies } = await request.storageState()
  const token = cookies.find((c) => c.name === 'moldy_csrf')?.value ?? ''
  return { 'X-CSRF-Token': token }
}

interface MessageRow {
  role: string
  attachments?: { id: string; filename: string; url: string }[] | null
}
interface FileRow {
  source: string
  id: string
  name: string
  message_id?: string | null
  editable: boolean
  preview_url: string
  download_url: string
}

test.describe('Chat attachments display', () => {
  test.skip(process.env.PW_SKIP_BACKEND === '1', 'Requires the FastAPI backend')

  let agentId: string
  let conversationId: string
  let uploadId: string
  const imageName = `e2e-photo-${Date.now()}.png`

  test.beforeAll(async ({ request }) => {
    const csrf = await login(request)
    const models = (await (await request.get(`${API}/api/models`)).json()) as {
      id: string
      provider: string
    }[]
    const scripted = models.find(isSeededScriptedModel)
    if (!scripted) throw new Error('e2e_scripted model should be seeded')
    agentId = (
      (await (
        await request.post(`${API}/api/agents`, {
          headers: csrf,
          data: {
            name: '사진 정리 도우미',
            system_prompt: 'x',
            model_id: scripted.id,
          },
        })
      ).json()) as { id: string }
    ).id
    conversationId = (
      (await (
        await request.post(`${API}/api/agents/${agentId}/conversations`, {
          headers: csrf,
          data: { title: 'Attachment display E2E' },
        })
      ).json()) as { id: string }
    ).id
  })

  test.afterAll(async ({ request }) => {
    if (!agentId) return
    const deleted = await request.delete(`${API}/api/agents/${agentId}`, {
      headers: await csrfHeader(request),
    })
    expect(deleted.ok(), `agent cleanup ${deleted.status()}`).toBeTruthy()
  })

  test('sent image renders inline, survives reload, and is echoed via the read path', async ({
    page,
    request,
  }) => {
    test.setTimeout(150_000)
    await page.goto(`/agents/${agentId}/conversations/${conversationId}`, {
      waitUntil: 'domcontentloaded',
    })

    const composer = page.getByPlaceholder('메시지 입력...')
    await expect(composer).toBeVisible({ timeout: 60_000 })

    const [chooser] = await Promise.all([
      page.waitForEvent('filechooser'),
      page.getByRole('button', { name: '파일 첨부' }).click(),
    ])
    await chooser.setFiles({ name: imageName, mimeType: 'image/png', buffer: PNG })
    await expect(page.getByText(imageName).first()).toBeVisible()

    const uploadResponse = page.waitForResponse(
      (r) => r.url().includes('/api/uploads') && r.request().method() === 'POST',
    )
    await composer.fill('Here is an image.')
    await page.getByRole('button', { name: /전송/ }).click()
    const upload = await uploadResponse
    expect(upload.status()).toBe(201)
    uploadId = ((await upload.json()) as { id: string }).id

    await expect(page.getByText('E2E scripted document model is ready.').first()).toBeVisible({
      timeout: 60_000,
    })

    const liveUserMsg = page.locator('[data-moldy-message-role="user"]').last()
    await expect(liveUserMsg.getByRole('img', { name: imageName })).toBeVisible({
      timeout: 25_000,
    })
    await expect(liveUserMsg).not.toContainText('[attachment:')

    await page.getByRole('button', { name: '파일 목록' }).click()
    await expect(page.getByText('내가 보낸 파일').first()).toBeVisible({ timeout: 10_000 })
    await expect(page.getByText('첨부').first()).toBeVisible()

    const envelope = (await (
      await request.get(`${API}/api/conversations/${conversationId}/messages`)
    ).json()) as { messages: MessageRow[] }
    const userWithAttachment = envelope.messages.find(
      (m) => m.role === 'user' && (m.attachments ?? []).some((a) => a.id === uploadId),
    )
    expect(userWithAttachment, 'user message should echo the attachment').toBeTruthy()

    await page.reload({ waitUntil: 'domcontentloaded' })
    const reloadedUserMsg = page.locator('[data-moldy-message-role="user"]').last()
    await expect(reloadedUserMsg.getByRole('img', { name: imageName })).toBeVisible({
      timeout: 30_000,
    })
    await expect(reloadedUserMsg).not.toContainText('[attachment:')
    await expect(reloadedUserMsg.getByText('첨부 이미지 설명', { exact: true })).toHaveCount(0)
    await reloadedUserMsg.getByRole('button', { name: `${imageName} 파일 열기` }).click()
    const original = page.getByRole('dialog').getByRole('img', { name: imageName })
    await expect(original).toBeVisible()
    await expect.poll(() => original.evaluate((img: HTMLImageElement) => img.naturalWidth)).toBe(1)
    await page.keyboard.press('Escape')
    await expect(page.getByRole('dialog')).toHaveCount(0)

    const files = (await (
      await request.get(`${API}/api/conversations/${conversationId}/files`)
    ).json()) as FileRow[]
    const attached = files.find((f) => f.id === uploadId)
    expect(attached, 'attachment should appear in /files').toBeTruthy()
    expect(attached?.source).toBe('attached')
    expect(attached?.name).toBe(imageName)
    expect(attached?.editable).toBe(false)
    expect(attached?.message_id, 'attachment should be linked to a message').toBeTruthy()
    expect(attached?.download_url).toContain(`/api/uploads/${uploadId}`)

    expect((await request.get(`${API}/api/uploads/${uploadId}`)).status()).toBe(200)
  })

  test('public share is a read-only transcript and excludes the private attachment', async ({
    request,
    browser,
  }: {
    request: APIRequestContext
    browser: Browser
  }) => {
    const shareRes = await request.post(`${API}/api/conversations/${conversationId}/share`, {
      headers: await csrfHeader(request),
    })
    expect(shareRes.ok(), `share create ${shareRes.status()}`).toBeTruthy()
    const shareToken = ((await shareRes.json()) as { share_token: string }).share_token
    expect(shareToken).toBeTruthy()

    const anon = await browser.newContext({ storageState: { cookies: [], origins: [] } })
    try {
      const sharedPage = await anon.newPage()
      const privateRequests: string[] = []
      sharedPage.on('request', (req) => {
        const { pathname } = new URL(req.url())
        if (pathname.startsWith('/api/conversations/')) privateRequests.push(pathname)
      })
      await sharedPage.goto(`${FRONTEND}/shared/${shareToken}`)
      const reply = sharedPage.getByText('E2E scripted document model is ready.').first()
      await expect(reply).toBeVisible()
      await expect(sharedPage.locator('[data-moldy-composer-input]')).toHaveCount(0)
      await expect(sharedPage.getByRole('img', { name: imageName })).toHaveCount(0)
      await sharedPage.reload()
      await expect(reply).toBeVisible()
      expect(privateRequests).toEqual([])

      const shared = (await (
        await anon.request.get(`${API}/api/shares/${shareToken}/messages`)
      ).json()) as { messages: MessageRow[] }
      for (const msg of shared.messages) {
        expect(msg.attachments ?? [], 'share view must not expose attachments').toHaveLength(0)
      }

      const anonFiles = await anon.request.get(`${API}/api/conversations/${conversationId}/files`)
      expect(anonFiles.status(), 'files endpoint must reject anon').toBeGreaterThanOrEqual(401)
      expect(anonFiles.ok()).toBeFalsy()

      const anonUpload = await anon.request.get(`${API}/api/uploads/${uploadId}`)
      expect(anonUpload.ok(), 'upload must reject anon').toBeFalsy()
    } finally {
      await anon.close()
    }
  })

  test('pinned attachment from a different conversation reaches the model', async ({ page }) => {
    const session = page.context().request
    const headers = await login(session)
    const composer = page.locator('textarea[data-moldy-composer-input="true"]').last()
    const openChat = async (title: string) => {
      const created = await session.post(`${API}/api/agents/${agentId}/conversations`, {
        headers,
        data: { title },
      })
      expect(created.ok()).toBeTruthy()
      const chat = (await created.json()) as { id: string }
      await page.goto(`/agents/${agentId}/conversations/${chat.id}`)
      await expect(composer).toBeEnabled({ timeout: 30000 })
      return chat.id
    }

    const capabilities = await session.get(`${API}/api/documents/capabilities`)
    expect(capabilities.ok()).toBe(true)
    expect(await capabilities.json()).toMatchObject({ read_v2: true })
    const sourceId = await openChat('원본 자료')
    const title = `review${Date.now()}`
    const name = `${title}.txt`
    const [chooser] = await Promise.all([
      page.waitForEvent('filechooser'),
      page.getByRole('button', { name: '파일 첨부' }).click(),
    ])
    await chooser.setFiles({
      name,
      mimeType: 'text/plain',
      buffer: Buffer.from('E2E_ROOM_HANDOFF_SAMPLE 7'),
    })
    await expect(page.getByText(name, { exact: true }).first()).toBeVisible()
    await composer.fill('첨부 자료를 읽어 주세요.')
    await composer.press('Enter')
    const reply = page.locator('[data-moldy-message-role="assistant"]').last()
    await expect(reply).toContainText('Evidence item 7.', { timeout: 30000 })
    const search = async () => {
      const result = await session.get(`${API}/api/documents/attachments?q=${title}`)
      expect(result.ok()).toBeTruthy()
      return ((await result.json()) as { items: { id: string; conversation_id: string }[] }).items
    }
    const original = await search()
    expect(original).toHaveLength(1)
    expect(original[0].conversation_id).toBe(sourceId)
    await openChat('독립 검토')
    await composer.pressSequentially(`@${title}`)
    await page.getByRole('option', { name: new RegExp(title) }).click()
    await composer.pressSequentially('이 자료를 읽어 주세요.')
    await composer.press('Enter')
    await expect(reply).toContainText('Evidence item 7.', { timeout: 30000 })
    expect(await search()).toEqual(original)
  })
})
