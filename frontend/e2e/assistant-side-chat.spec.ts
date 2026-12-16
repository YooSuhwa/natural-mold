import type { APIRequestContext } from '@playwright/test'
import { randomUUID } from 'node:crypto'
import { z } from 'zod'

import {
  API_BASE,
  apiDeleteOk,
  apiGetJson,
  apiPostJson,
  expect,
  isRecord,
  loginApi,
  test as base,
  type CsrfHeaders,
} from './fixtures'
import { isSeededScriptedModel } from './helpers/scripted-model'
import { acceptedPhysicalRun, readAgUiRunInput } from './helpers/ag-ui-run-receipt'
import { agUiRunsRoute } from './helpers/ag-ui-stream-acceptance'
import { waitForRunStatus } from './langgraph-v3-helpers'

interface SideChatFixture {
  readonly agentId: string
  readonly conversationId: string
  readonly csrfHeaders: CsrfHeaders
}

function idFrom(value: unknown, label: string): string {
  if (!isRecord(value) || typeof value.id !== 'string') {
    throw new Error(`${label} did not return an id`)
  }
  return value.id
}

async function createSideChatFixture(request: APIRequestContext): Promise<SideChatFixture> {
  const csrfHeaders = await loginApi(request)
  const models = await apiGetJson(request, `${API_BASE}/api/models`)
  if (!Array.isArray(models)) throw new Error('Models response was not an array')
  const scripted = models.find(isSeededScriptedModel)
  if (!scripted) throw new Error('The isolated scripted model was not seeded')

  const agent = await apiPostJson(request, `${API_BASE}/api/agents`, csrfHeaders, {
    name: '업무 정리 비서',
    system_prompt: 'Exercise the independent assistant side chat.',
    model_id: scripted.id,
  })
  const agentId = idFrom(agent, 'Side chat agent')
  const conversation = await apiPostJson(
    request,
    `${API_BASE}/api/agents/${agentId}/conversations`,
    csrfHeaders,
    { title: '프로젝트 메모' },
  )
  return {
    agentId,
    conversationId: idFrom(conversation, 'Side chat conversation'),
    csrfHeaders,
  }
}

const test = base.extend<{ fixture: SideChatFixture }>({
  fixture: async ({ request }, provide) => {
    const fixture = await createSideChatFixture(request)
    try {
      await provide(fixture)
    } finally {
      await apiDeleteOk(request, `${API_BASE}/api/agents/${fixture.agentId}`, fixture.csrfHeaders)
    }
  },
})

test.describe('Independent assistant side chat', () => {
  test('keeps the Assistant draft when Enter is pressed during a run', async ({ page, fixture }) => {
    await page.goto(`/agents/${fixture.agentId}/settings`)
    await page.getByRole('button', { name: 'AI Assistant' }).click()
    const panel = page.getByTestId('assistant-side-chat')
    const input = panel.locator('textarea[data-moldy-composer-input]')
    const gate = Promise.withResolvers<void>()
    let requests = 0
    await page.route(agUiRunsRoute(), async (route) => {
      if (route.request().method() !== 'POST') return route.continue()
      ++requests
      const response = await route.fetch()
      await gate.promise
      await route.fulfill({ response })
    })
    try {
      await input.fill('E2E_SLOW_STREAM')
      await panel.getByRole('button', { name: '전송', exact: true }).click()
      await expect.poll(() => requests).toBe(1)
      await input.fill('보존할 다음 초안')
      await input.press('Enter')
      await expect(input).toHaveValue('보존할 다음 초안')
      await expect(panel.getByRole('button', { name: '다음 요청으로 대기' })).toHaveCount(0)
      await expect(panel.getByRole('button', { name: '지금 반영' })).toHaveCount(0)
    } finally {
      gate.resolve()
      await page.unrouteAll({ behavior: 'wait' })
    }
    expect(requests).toBe(1)
  })

  test('isolates the main draft and retains the side transcript across close and navigation', async ({
    page,
    request,
    errors,
    fixture,
  }, testInfo) => {
    const canceledHistoryReads: string[] = []
    let closedPanel = false
    page.on('requestfailed', (outgoing) => {
      const path = new URL(outgoing.url()).pathname
      if (
        closedPanel &&
        outgoing.method() === 'GET' &&
        outgoing.failure()?.errorText === 'net::ERR_ABORTED' &&
        /^\/api\/conversations\/[^/]+\/ag-ui\/(?:snapshot|history-page)$/.test(path)
      ) {
        canceledHistoryReads.push(path)
      }
    })
    await page.goto(`/agents/${fixture.agentId}/conversations/${fixture.conversationId}`)
    const main = page.getByRole('main')
    const mainComposer = main.locator('textarea[data-moldy-composer-input="true"]')
    await mainComposer.fill('main draft remains independent')

    const bindingPromise = page.waitForResponse((response) =>
      response.url().endsWith(`/api/agents/${fixture.agentId}/assistant/conversation/global`),
    )
    await page.getByRole('button', { name: 'AI Assistant' }).click()
    const binding = await bindingPromise
    expect(binding.status()).toBe(200)
    const assistant = await binding.json()
    expect(assistant.conversation_id).not.toBe(fixture.conversationId)
    const sideChat = page.getByTestId('assistant-side-chat')
    const sideComposer = sideChat.locator('textarea[data-moldy-composer-input="true"]')
    await sideComposer.fill('side transcript survives')
    const sideResponse = page.waitForResponse(
      (response) => !!readAgUiRunInput(response.request(), assistant.conversation_id),
    )
    await sideChat.getByRole('button', { name: '전송' }).click()
    const submitted = await sideResponse
    expect(submitted.status()).toBe(200)
    const physical = await acceptedPhysicalRun(request, submitted)
    await waitForRunStatus(request, assistant.conversation_id, physical, 'completed')
    await expect(sideChat.getByText('side transcript survives')).toBeVisible()
    await expect(sideChat.getByRole('button', { name: '전송' })).toBeVisible()
    await expect(mainComposer).toHaveValue('main draft remains independent')

    closedPanel = true
    await sideChat.getByRole('button', { name: '닫기' }).click()
    await expect(sideChat).toBeHidden()
    await expect(page.getByRole('button', { name: 'AI Assistant' })).toBeFocused()
    await main.getByRole('button', { name: '더보기 메뉴' }).click()
    const settingsItem = page.getByRole('menuitem', { name: '설정' })
    await settingsItem.hover()
    await settingsItem.dispatchEvent('click')
    await expect(page).toHaveURL(new RegExp(`/agents/${fixture.agentId}/settings`))
    const settingsName = main.getByPlaceholder('에이전트 이름')
    await settingsName.fill('업무 메모 도우미')

    await page.getByRole('button', { name: 'AI Assistant' }).click()
    await expect(
      page.getByTestId('assistant-side-chat').getByText('side transcript survives'),
    ).toBeVisible()
    await expect(page.getByTestId('assistant-side-chat')).not.toHaveAttribute('aria-modal')
    await expect(main.getByRole('button', { name: '저장', exact: true }).first()).toBeEnabled()
    await expect(settingsName).toHaveValue('업무 메모 도우미')
    await page.screenshot({ path: testInfo.outputPath('desktop-retained-side-chat.png') })
    await page.setViewportSize({ width: 1600, height: 900 })
    await page.screenshot({ path: testInfo.outputPath('wide-retained-side-chat.png') })
    expect(errors.console).toEqual([])
    expect(errors.page).toEqual([])
    const expectedPaths = [assistant.conversation_id, fixture.conversationId].flatMap((id) =>
      ['snapshot', 'history-page'].map((read) => `/api/conversations/${id}/ag-ui/${read}`),
    )
    const onlyDetachedHistory =
      canceledHistoryReads.length > 0 &&
      canceledHistoryReads.every((path) => expectedPaths.includes(path))
    expect(
      errors.network.filter((code) => !(onlyDetachedHistory && code === 'api_request_abort')),
      JSON.stringify(canceledHistoryReads),
    ).toEqual([])
  })

  test('recovers the side composer after a failed request without touching the main transcript', async ({
    page,
    request,
    fixture,
  }) => {
    let sideRequests = 0
    let failSideRequests = true
    await page.goto(`/agents/${fixture.agentId}/conversations/${fixture.conversationId}`)
    const main = page.getByRole('main')
    const bindingPromise = page.waitForResponse((response) =>
      response.url().endsWith(`/api/agents/${fixture.agentId}/assistant/conversation/global`),
    )
    await page.getByRole('button', { name: 'AI Assistant' }).click()
    const binding = await bindingPromise
    expect(binding.status()).toBe(200)
    const { conversation_id: assistantId } = await binding.json()
    expect(typeof assistantId).toBe('string')
    await page.route(agUiRunsRoute(assistantId), async (route) => {
      sideRequests += 1
      if (failSideRequests) {
        await route.fulfill({
          status: 503,
          contentType: 'application/json',
          body: JSON.stringify({ error: { code: 'side_chat_probe', message: 'Side chat probe' } }),
        })
        return
      }
      await route.continue()
    })
    const sideChat = page.getByTestId('assistant-side-chat')
    const composer = sideChat.locator('textarea[data-moldy-composer-input="true"]')

    await composer.fill('first side request fails')
    await sideChat.getByRole('button', { name: '전송' }).click()
    await expect.poll(() => sideRequests).toBeGreaterThan(0)
    await sideChat.getByRole('button', { name: '닫기' }).click()
    const failedRequestCount = sideRequests
    failSideRequests = false
    await page.getByRole('button', { name: 'AI Assistant' }).click()
    const recoveredSideChat = page.getByTestId('assistant-side-chat')
    const recoveredComposer = recoveredSideChat.locator(
      'textarea[data-moldy-composer-input="true"]',
    )
    await recoveredComposer.fill('side recovery request')
    await expect(recoveredSideChat.getByRole('button', { name: '전송' })).toBeEnabled()
    const [recovered] = await Promise.all([
      page.waitForResponse((response) => !!readAgUiRunInput(response.request(), assistantId)),
      recoveredSideChat.getByRole('button', { name: '전송' }).click(),
    ])
    expect(recovered.status()).toBe(200)
    const runId = await acceptedPhysicalRun(request, recovered)
    await waitForRunStatus(request, assistantId, runId, 'completed')

    await expect.poll(() => sideRequests).toBeGreaterThan(failedRequestCount)
    await expect(recoveredSideChat.getByText('side recovery request')).toBeVisible()
    await expect(main.getByText('side recovery request')).toHaveCount(0)
  })

  test('uses the mobile dialog focus cycle', async ({ page, errors, fixture }, testInfo) => {
    await page.goto(`/agents/${fixture.agentId}/settings`)
    const desktopTrigger = page.getByRole('button', { name: 'AI Assistant' })
    const restored = new Set<string>()
    page.on('requestfinished', (request) => {
      const path = new URL(request.url()).pathname
      const match = /^\/api\/conversations\/([^/]+)\/ag-ui\/(?:snapshot|history-page)$/.exec(path)
      if (match && request.method() === 'GET') restored.add(match[1])
    })
    const [binding] = await Promise.all([
      page.waitForResponse((response) =>
        response.url().endsWith(`/api/agents/${fixture.agentId}/assistant/conversation/global`),
      ),
      desktopTrigger.click(),
    ])
    expect(binding.ok()).toBe(true)
    const { conversation_id: sideId } = z
      .object({ conversation_id: z.string().uuid() })
      .parse(await binding.json())
    const desktopSideChat = page.getByTestId('assistant-side-chat')
    await expect(desktopSideChat).toBeVisible()
    await expect.poll(() => restored.has(sideId)).toBe(true)
    await expect(
      desktopSideChat.locator('textarea[data-moldy-composer-input="true"]'),
    ).toBeEnabled()
    await desktopSideChat.getByRole('button', { name: '닫기' }).click()
    await expect(desktopSideChat).toBeHidden()
    await expect(desktopTrigger).toBeFocused()
    await page.setViewportSize({ width: 390, height: 844 })
    const trigger = page.getByRole('button', { name: 'AI Assistant' })

    restored.clear()
    await trigger.click()
    const dialog = page.getByRole('dialog', { name: 'AI Assistant' })
    const composer = dialog.locator('textarea[data-moldy-composer-input="true"]')
    await expect.poll(() => restored.has(sideId)).toBe(true)
    await expect(composer).toBeFocused()
    await expect
      .poll(() => dialog.evaluate((element) => getComputedStyle(element).opacity))
      .toBe('1')
    await page.screenshot({ path: testInfo.outputPath('mobile-side-chat-focus.png') })
    await dialog.getByRole('button', { name: '닫기' }).click()

    await expect(dialog).toBeHidden()
    await expect(trigger).toBeFocused()
    expect(errors.console).toEqual([])
    expect(errors.page).toEqual([])
    await expect.poll(() => errors.network).toEqual([])
  })

  test('restores settings approval, rejects stale decisions, and commits one edit', async ({
    page,
    request,
    fixture,
  }) => {
    test.setTimeout(75_000)
    const agentRoute = `${API_BASE}/api/agents/${fixture.agentId}`
    const agent = z.object({ system_prompt: z.string() })
    async function savedPrompt() {
      return agent.parse(await apiGetJson(request, agentRoute)).system_prompt
    }
    const original = await savedPrompt()
    const bindingPromise = page.waitForResponse((response) =>
      response.url().endsWith(`/api/agents/${fixture.agentId}/assistant/conversation/settings`),
    )
    await page.goto(`/agents/${fixture.agentId}/settings`)
    await page.getByRole('tab', { name: '대화로 수정하기' }).click()
    const binding = await bindingPromise
    expect(binding.status()).toBe(200)
    const { conversation_id: id } = z
      .object({ conversation_id: z.string().uuid() })
      .parse(await binding.json())
    const settings = page.getByRole('tabpanel', { name: '대화로 수정하기' })
    const send = async (text: string) => {
      await settings
        .locator('textarea[data-moldy-composer-input="true"]')
        .fill(`E2E_ASSISTANT_EDIT: ${text}`)
      await settings.getByRole('button', { name: '전송' }).click()
      await expect(settings.getByTestId('approval-approve-button')).toBeVisible()
    }
    const decision = async (button: ReturnType<typeof settings.getByRole>) => {
      const [response] = await Promise.all([
        page.waitForResponse(
          (candidate) => !!readAgUiRunInput(candidate.request(), id)?.resume?.length,
        ),
        button.click(),
      ])
      expect(response.status()).toBe(200)
      await waitForRunStatus(request, id, await acceptedPhysicalRun(request, response), 'completed')
      const input = readAgUiRunInput(response.request(), id)
      if (!input) throw new Error('Missing assistant approval submission')
      return input
    }

    await send('This rejected prompt must never be applied.')
    await page.reload()
    await page.getByRole('tab', { name: '대화로 수정하기' }).click()
    await settings.getByRole('button', { name: '거절', exact: true }).click()
    const rejected = await decision(
      settings.getByRole('button', { name: '거절 확인', exact: true }),
    )
    expect(await savedPrompt()).toBe(original)
    const stale = await request.post(`${API_BASE}/api/conversations/${id}/ag-ui/runs`, {
      headers: fixture.csrfHeaders,
      data: { ...rejected, runId: randomUUID() },
    })
    expect(stale.status()).toBe(409)

    const replacement = 'Only answer questions about the visitor program.'
    await send(replacement)
    await decision(settings.getByTestId('approval-approve-button'))
    await expect.poll(savedPrompt).toBe(replacement)
    await expect(page.getByPlaceholder('에이전트 지침을 입력하세요')).toHaveValue(replacement)
  })
})
