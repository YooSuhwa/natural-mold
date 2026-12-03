import { randomUUID } from 'node:crypto'
import { writeFile } from 'node:fs/promises'
import { join } from 'node:path'
import { z } from 'zod'
import { ONBOARDING_DISMISSED_FLAG, SUPER_USER_WELCOMED_FLAG } from '../src/lib/auth/session-flags'
import { API_BASE, apiDeleteOk, apiGetJson, apiPostJson, expect, loginApi, test } from './fixtures'
import { SCRIPTED_MODEL, SCRIPTED_PROVIDER, sendMessageForRun, waitForRunStatus } from './langgraph-v3-helpers'

test.skip(process.env.PW_SKIP_BACKEND === '1', 'Requires the FastAPI backend')


const expectsPagination = true
const fixtureTurns = [11, 50, 100]
const id = z.object({ id: z.string().uuid() })
const prompt = (index: number) => `History pagination fixture turn ${index}`

test('opens short and long histories and restores every message across history pages', async ({
  context,
  request,
}) => {
  test.setTimeout(420_000)
  await context.addInitScript(
    ({ onboarding, welcome }) => {
      if (window.top !== window) return
      sessionStorage.setItem(onboarding, '1')
      sessionStorage.setItem(welcome, '1')
    },
    { onboarding: ONBOARDING_DISMISSED_FLAG, welcome: SUPER_USER_WELCOMED_FLAG },
  )
  const csrf = await loginApi(request)
  const models = z
    .array(id.extend({ provider: z.string(), model_name: z.string() }))
    .parse(await apiGetJson(request, `${API_BASE}/api/models`))
  const model = models.find(
    (row) => row.provider === SCRIPTED_PROVIDER && row.model_name === SCRIPTED_MODEL,
  )
  if (!model) throw new Error('The scripted model is required for the history fixture')
  const agent = id.parse(
    await apiPostJson(request, `${API_BASE}/api/agents`, csrf, {
      name: 'AG-UI history pagination fixture',
      model_id: model.id,
      system_prompt: 'Answer the local scripted history fixture.',
    }),
  )
  try {
    const conversation = id.parse(
      await apiPostJson(request, `${API_BASE}/api/agents/${agent.id}/conversations`, csrf, {
        title: 'AG-UI history pagination fixture',
      }),
    )
    const base = `${API_BASE}/api/conversations/${conversation.id}/ag-ui`
    const entryPath = new URL(base).pathname + (expectsPagination ? '/history-page' : '/snapshot')
    const results = []
    for (let index = 1; index <= 100; index++) {
      const run = await request.post(base + '/runs', {
        headers: csrf,
        data: {
          runId: randomUUID(),
          threadId: conversation.id,
          protocolVersion: '1.0',
          messages: [{ id: randomUUID(), role: 'user', content: prompt(index) }],
        },
      })
      expect(run.ok()).toBe(true)
      expect(await run.text()).toMatch(/"type"\s*:\s*"RUN_FINISHED"/)
      if (!fixtureTurns.includes(index)) continue

      const samples = []
      for (let attempt = 0; attempt < 3; attempt++) {
        const page = await context.newPage()
        try {
          const users = page.locator('[data-moldy-message-role="user"]')
          const assistants = page.locator('[data-moldy-message-role="assistant"]')
          const entry = page.waitForResponse(
            (response) => response.ok() && new URL(response.url()).pathname === entryPath,
            { timeout: 30_000 },
          )
          const started = performance.now()
          const [initial] = await Promise.all([
            entry,
            page.goto(`/agents/${agent.id}/conversations/${conversation.id}`, {
              waitUntil: 'commit',
            }),
          ])
          const initialPage = (await initial.json()) as { olderCursor?: string }
          if (expectsPagination) expect(initialPage.olderCursor).toEqual(expect.any(String))
          await expect(users.last()).toContainText(prompt(index))
          await expect(assistants.last()).toBeVisible()
          samples.push(Math.round(performance.now() - started))
          await expect(users).toHaveCount(expectsPagination ? 10 : index)
          await expect(assistants).toHaveCount(expectsPagination ? 10 : index)
          const older = page.getByTestId('chat-load-older-messages')
          if (expectsPagination && attempt === 2) {
            for (let count = 10; count < index; count += 10) {
              await page.bringToFront()
              await expect(
                older,
                `before loading history from ${count}/${index} turns`,
              ).toBeVisible()
              const [olderResponse] = await Promise.all([
                page.waitForResponse((response) => {
                  const url = new URL(response.url())
                  return url.pathname === entryPath && url.searchParams.has('before')
                }),
                older.click({ timeout: 10_000 }),
              ])
              expect(olderResponse.ok()).toBeTruthy()
              await expect(users).toHaveCount(Math.min(count + 10, index))
              await expect(assistants).toHaveCount(Math.min(count + 10, index))
            }
            await expect(older).toHaveCount(0)
            for (let position = 0; position < index; position++) {
              await expect(
                users.nth(position).getByText(prompt(position + 1), { exact: true }),
              ).toHaveCount(1)
            }
            for (const messages of [users, assistants]) {
              const ids = await messages.evaluateAll((rows) =>
                rows.map((row) => row.getAttribute('data-moldy-message-id')),
              )
              expect(ids.every(Boolean)).toBe(true)
              expect(new Set(ids).size).toBe(index)
            }
            if (index === 100) {
              // Once the reader returns to the bottom, a new 1:1 turn follows the live tail.
              await assistants.last().scrollIntoViewIfNeeded()
              const next = prompt(index + 1)
              const run = await sendMessageForRun(page, conversation.id, next)
              await waitForRunStatus(request, conversation.id, run, 'completed')
              await expect(users.last()).toContainText(next)
              await expect(assistants).toHaveCount(index + 1)
              await expect(assistants.last()).toBeInViewport()
            }
          }
        } finally {
          await page.close()
        }
      }
      results.push({ turns: index, initialVisibleMs: samples, paged: expectsPagination })
      const output = process.env.MOLDY_AGUI_EVIDENCE_DIR
      if (output)
        await writeFile(join(output, 'browser-history-latency.json'), JSON.stringify(results))
    }
    if (expectsPagination) {
      const page = await context.newPage()
      try {
        await page.goto(`/agents/${agent.id}/conversations/${conversation.id}`)
        const users = page.locator('[data-moldy-message-role="user"]')
        await expect(users).toHaveCount(10)
        await page.bringToFront()
        await page.locator('textarea[data-moldy-composer-input="true"]').last().click({
          timeout: 10_000,
        })
        await page.keyboard.press('ControlOrMeta+f')
        const search = page.getByRole('textbox', { name: '대화 내 검색' })
        await expect(search).toBeVisible()
        await search.fill(prompt(1))
        await expect(users.first()).toContainText(prompt(1))
        await expect(users).toHaveCount(100)
        await expect(page.getByRole('search').getByText(/^1\/[1-9]\d*$/)).toBeVisible()
      } finally {
        await page.close()
      }
    }
  } finally {
    await apiDeleteOk(request, `${API_BASE}/api/agents/${agent.id}`, csrf)
  }
})
