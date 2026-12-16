import { scriptedModelId } from './helpers/scripted-model'
import { test, expect } from './fixtures'
import type { APIRequestContext } from '@playwright/test'
import { sendMessageForRun } from './langgraph-v3-helpers'
import { retireSeededRun } from './helpers/seeded-run-cleanup'

const BACKEND_PORT = process.env.E2E_BACKEND_PORT ?? '8001'
const API_BASE = process.env.E2E_API_BASE_URL ?? `http://localhost:${BACKEND_PORT}`
const E2E_EMAIL = process.env.E2E_USER_EMAIL ?? process.env.E2E_EMAIL ?? 'playwright-e2e@moldy.dev'
const E2E_PASSWORD =
  process.env.E2E_USER_PASSWORD ?? process.env.E2E_PASSWORD ?? 'correct horse battery staple 42'

type CsrfHeaders = Record<string, string>

async function loginApi(request: APIRequestContext): Promise<CsrfHeaders> {
  const res = await request.post(`${API_BASE}/api/auth/login`, {
    data: { email: E2E_EMAIL, password: E2E_PASSWORD },
  })
  expect(res.ok()).toBeTruthy()
  const body = (await res.json()) as { csrf_token: string }
  return { 'X-CSRF-Token': body.csrf_token }
}

async function firstModelId(request: APIRequestContext): Promise<string> {
  const res = await request.get(`${API_BASE}/api/models`)
  expect(res.ok()).toBeTruthy()
  const models = (await res.json()) as { id: string }[]
  expect(models.length).toBeGreaterThan(0)
  return models[0].id
}

async function createAgent(
  request: APIRequestContext,
  csrfHeaders: CsrfHeaders,
  modelId: string,
  name: string,
): Promise<string> {
  const res = await request.post(`${API_BASE}/api/agents`, {
    headers: csrfHeaders,
    data: {
      name,
      system_prompt: 'You are an E2E chat run lifecycle contract agent.',
      model_id: modelId,
    },
  })
  expect(res.ok()).toBeTruthy()
  const agent = (await res.json()) as { id: string }
  return agent.id
}

async function createConversation(
  request: APIRequestContext,
  csrfHeaders: CsrfHeaders,
  agentId: string,
  title: string,
): Promise<string> {
  const res = await request.post(`${API_BASE}/api/agents/${agentId}/conversations`, {
    headers: csrfHeaders,
    data: { title },
  })
  expect(res.ok()).toBeTruthy()
  const conversation = (await res.json()) as { id: string }
  return conversation.id
}

async function waitForRunStatus(
  request: APIRequestContext,
  conversationId: string,
  runId: string,
  status: string,
): Promise<{ id: string; status: string }> {
  const deadline = Date.now() + 15_000
  while (Date.now() < deadline) {
    const res = await request.get(`${API_BASE}/api/conversations/${conversationId}/runs/${runId}`)
    expect(res.ok()).toBeTruthy()
    const run = (await res.json()) as { id: string; status: string }
    if (run.status === status) return run
    await new Promise((resolve) => setTimeout(resolve, 250))
  }
  throw new Error(`Timed out waiting for run ${runId} status ${status}`)
}

test.describe('Chat run lifecycle API contract', () => {
  test.skip(process.env.PW_SKIP_BACKEND === '1', 'Requires the FastAPI backend')
  test.skip(
    process.env.E2E_TEST_HELPERS_ENABLED !== 'true',
    'Requires E2E_TEST_HELPERS_ENABLED=true for run seeding',
  )

  test('P2 keeps a run active across session navigation and re-attaches on return', async ({
    page,
    request,
    errors,
  }) => {
    const csrfHeaders = await loginApi(request)
    const modelId = await scriptedModelId(request)
    const agentId = await createAgent(
      request,
      csrfHeaders,
      modelId,
      `E2E Chat Run P2 ${Date.now()}`,
    )

    try {
      const conversationA = await createConversation(request, csrfHeaders, agentId, 'P2 slow run A')
      const conversationB = await createConversation(
        request,
        csrfHeaders,
        agentId,
        'P2 other session B',
      )

      await page.goto(`/agents/${agentId}/conversations/${conversationA}`)
      const runId = await sendMessageForRun(page, conversationA, 'E2E_SLOW_STREAM')
      await waitForRunStatus(request, conversationA, runId, 'running')

      const spinnerA = page.locator(`[data-moldy-run-spinner="${conversationA}"]`)
      await expect(spinnerA).toBeVisible({ timeout: 10_000 })

      const selectSession = async (conversationId: string) => {
        const href = `/agents/${agentId}/conversations/${conversationId}`
        const [history] = await Promise.all([
          page.waitForResponse(
            (response) =>
              new URL(response.url()).pathname ===
                `/api/conversations/${conversationId}/ag-ui/history-page` &&
              response.request().method() === 'GET',
          ),
          page.goto(href),
        ])
        expect(history.ok()).toBe(true)
        expect(await history.json()).toMatchObject({ history: { threadId: conversationId } })
        await expect(page).toHaveURL(new RegExp(`/conversations/${conversationId}$`))
        await expect(page.locator('main textarea[data-moldy-composer-input="true"]')).toBeVisible()
      }
      await selectSession(conversationB)
      await expect(spinnerA).toBeVisible({ timeout: 10_000 })

      await selectSession(conversationA)
      await expect(page.getByText(/E2E slow stream completed/)).toBeVisible({
        timeout: 30_000,
      })
      await expect(spinnerA).toBeHidden({ timeout: 10_000 })
      await waitForRunStatus(request, conversationA, runId, 'completed')

      expect(errors.console).toEqual([])
      expect(errors.network).toEqual([])
    } finally {
      await request.delete(`${API_BASE}/api/agents/${agentId}`, { headers: csrfHeaders })
    }
  })

  test('P4 refresh restores the running indicator and re-attaches to the active run', async ({
    page,
    request,
    errors,
  }) => {
    const csrfHeaders = await loginApi(request)
    const modelId = await scriptedModelId(request)
    const agentId = await createAgent(
      request,
      csrfHeaders,
      modelId,
      `E2E Chat Run P4 ${Date.now()}`,
    )

    try {
      const conversationId = await createConversation(
        request,
        csrfHeaders,
        agentId,
        'P4 refresh restore',
      )

      await page.goto(`/agents/${agentId}/conversations/${conversationId}`)
      const runId = await sendMessageForRun(page, conversationId, 'E2E_SLOW_STREAM')
      await waitForRunStatus(request, conversationId, runId, 'running')

      const spinner = page.locator(`[data-moldy-run-spinner="${conversationId}"]`)
      await expect(spinner).toBeVisible({ timeout: 10_000 })

      // Finish only page setup requests. The slow stream must still be running.
      await errors.expectReadyForReload(conversationId)
      await waitForRunStatus(request, conversationId, runId, 'running')
      await page.reload()

      await expect(spinner).toBeVisible({ timeout: 10_000 })

      await expect(page.getByText(/E2E slow stream completed/)).toBeVisible({
        timeout: 30_000,
      })
      await expect(spinner).toBeHidden({ timeout: 10_000 })

      expect(errors.console).toEqual([])
      expect(errors.network).toEqual([])
    } finally {
      await request.delete(`${API_BASE}/api/agents/${agentId}`, { headers: csrfHeaders })
    }
  })

  test('P3 Stop cancels the server run and clears the session spinner', async ({
    page,
    request,
    errors,
  }) => {
    const csrfHeaders = await loginApi(request)
    const modelId = await scriptedModelId(request)
    const agentId = await createAgent(
      request,
      csrfHeaders,
      modelId,
      `E2E Chat Run P3 Cancel ${Date.now()}`,
    )

    try {
      const conversationId = await createConversation(
        request,
        csrfHeaders,
        agentId,
        'P3 cancel slow run',
      )

      await page.goto(`/agents/${agentId}/conversations/${conversationId}`)
      const runId = await sendMessageForRun(page, conversationId, 'E2E_SLOW_STREAM')

      const spinner = page.locator(`[data-moldy-run-spinner="${conversationId}"]`)
      await expect(spinner).toBeVisible({ timeout: 10_000 })
      await waitForRunStatus(request, conversationId, runId, 'running')

      const cancelResponsePromise = page.waitForResponse((response) => {
        if (response.request().method() !== 'POST') return false
        const url = response.url()
        return (
          url.includes(`/api/conversations/${conversationId}/runs/${runId}/cancel`) ||
          url.includes(`/threads/${conversationId}/runs/${runId}/cancel`)
        )
      })
      await page.locator('[data-moldy-stop-button="true"]').click()
      const cancelResponse = await cancelResponsePromise
      expect(cancelResponse.ok()).toBeTruthy()

      await waitForRunStatus(request, conversationId, runId, 'canceled')
      await expect(spinner).toBeHidden({ timeout: 10_000 })
      await expect(page.getByText(/중단됨|Canceled/)).toBeVisible({ timeout: 10_000 })

      expect(errors.console).toEqual([])
      expect(errors.network).toEqual([])
    } finally {
      await request.delete(`${API_BASE}/api/agents/${agentId}`, { headers: csrfHeaders })
    }
  })

  test('P3 stale active run clears spinner and shows stale copy', async ({
    page,
    request,
    errors,
  }) => {
    const csrfHeaders = await loginApi(request)
    const modelId = await scriptedModelId(request)
    const agentId = await createAgent(
      request,
      csrfHeaders,
      modelId,
      `E2E Chat Run P3 Stale ${Date.now()}`,
    )

    try {
      const conversationId = await createConversation(request, csrfHeaders, agentId, 'P3 stale run')

      const seedRes = await request.post(
        `${API_BASE}/api/e2e/conversations/${conversationId}/runs`,
        {
          headers: csrfHeaders,
          data: {
            status: 'running',
            source: 'chat',
            input_preview: 'stale run',
          },
        },
      )
      expect(seedRes.ok()).toBeTruthy()
      const seededRun = (await seedRes.json()) as { id: string; status: string }
      expect(seededRun.status).toBe('running')

      const e2eConversation = `${API_BASE}/api/e2e/conversations/${conversationId}`
      const chatPath = `/agents/${agentId}/conversations/${conversationId}`
      const [initialSnapshot, attached] = await Promise.all([
        page.waitForResponse((response) =>
          new URL(response.url()).pathname.endsWith(`/${conversationId}/ag-ui/history-page`),
        ),
        page.waitForResponse((response) =>
          new URL(response.url()).pathname.endsWith(`/${conversationId}/ag-ui/stream`),
        ),
        page.goto(chatPath),
      ])
      const { history: snapshot } = await initialSnapshot.json()
      expect(snapshot).toMatchObject({
        activeRunId: expect.any(String),
        physicalRunId: seededRun.id,
        runStatus: 'running',
      })
      const publicRunId = snapshot.activeRunId
      expect(attached.headers()['x-run-id']).toBe(publicRunId)
      expect(attached.headers()['x-moldy-run-id']).toBe(seededRun.id)
      await retireSeededRun(request, { url: e2eConversation, runId: seededRun.id, csrfHeaders })

      const staleNotice = page.locator('p').filter({ hasText: /응답이 끊어져 일부가 누락/ })
      const spinner = page.locator(`[data-moldy-run-spinner="${conversationId}"]`)
      await expect(staleNotice).toBeVisible({ timeout: 15_000 })
      await waitForRunStatus(request, conversationId, seededRun.id, 'stale')
      await expect(spinner).toBeHidden({ timeout: 10_000 })
      await expect
        .poll(() => errors.confirmStaleReattachment(conversationId, publicRunId, seededRun.id))
        .toBe(true)
      expect(errors.network).toEqual([])
      await errors.expectReadyForReload(conversationId)
      const [restored] = await Promise.all([
        page.waitForResponse(
          (response) =>
            response.request().method() === 'GET' &&
            new URL(response.url()).pathname ===
              `/api/conversations/${conversationId}/ag-ui/history-page`,
        ),
        page.reload(),
      ])
      expect(restored.ok()).toBe(true)
      expect(await restored.json()).toMatchObject({ history: { threadId: conversationId } })
      await expect(staleNotice).toHaveCount(1)
      await expect(staleNotice).toBeVisible()
      await expect(spinner).toBeHidden()
      expect(errors.console).toEqual([])
      expect(errors.network).toEqual([])
    } finally {
      await request.delete(`${API_BASE}/api/agents/${agentId}`, { headers: csrfHeaders })
    }
  })

  test('P3 interrupted run shows action-required marker without spinner', async ({
    page,
    request,
    errors,
  }) => {
    const csrfHeaders = await loginApi(request)
    const modelId = await scriptedModelId(request)
    const agentId = await createAgent(
      request,
      csrfHeaders,
      modelId,
      `E2E Chat Run P3 HITL ${Date.now()}`,
    )

    try {
      const conversationId = await createConversation(
        request,
        csrfHeaders,
        agentId,
        'P3 action required run',
      )

      const seedRes = await request.post(
        `${API_BASE}/api/e2e/conversations/${conversationId}/runs`,
        {
          headers: csrfHeaders,
          data: {
            status: 'interrupted',
            source: 'chat',
            input_preview: 'needs approval',
            interrupt_id: 'e2e-approval',
          },
        },
      )
      expect(seedRes.ok()).toBeTruthy()
      const seededRun = (await seedRes.json()) as { id: string; status: string }
      expect(seededRun.status).toBe('interrupted')

      await page.goto(`/agents/${agentId}/conversations/${conversationId}`)
      await expect(page.locator(`[data-moldy-run-attention="${conversationId}"]`)).toBeVisible({
        timeout: 10_000,
      })
      await expect(page.locator(`[data-moldy-run-spinner="${conversationId}"]`)).toBeHidden()

      expect(errors.console).toEqual([])
      expect(errors.network).toEqual([])
    } finally {
      await request.delete(`${API_BASE}/api/agents/${agentId}`, { headers: csrfHeaders })
    }
  })
})
