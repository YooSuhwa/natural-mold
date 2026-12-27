import type { APIRequestContext, Page } from '@playwright/test'
import { z } from 'zod'

import { API_BASE, apiDeleteOk, apiGetJson, apiPostJson, expect, loginApi } from '../fixtures'
import { waitForAgUiStart } from './ag-ui-run-receipt'
import { readOwnedChatMessages } from './chat-history-evidence'
import { scriptedModelId } from './scripted-model'

export const ready = { timeout: 45_000 }
const resource = z.object({ id: z.string().uuid() })

export function requireScriptedStack() {
  if (process.env.E2E_LANE !== 'scripted' || !process.env.MOLDY_TEST_RUN_ROOT) {
    throw new Error('Gateway scenarios require an isolated scripted installation.')
  }
}

export async function createGatewayChat(
  request: APIRequestContext,
  name: string,
  runtimePolicy?: Record<string, unknown>,
) {
  requireScriptedStack()
  const csrf = await loginApi(request)
  const agent = resource.parse(
    await apiPostJson(request, API_BASE + '/api/agents', csrf, {
      name,
      model_id: await scriptedModelId(request),
      system_prompt: 'Respond to the user in this conversation.',
      runtime_policy: runtimePolicy,
    }),
  )
  const agentUrl = API_BASE + '/api/agents/' + agent.id
  const chat = resource.parse(
    await apiPostJson(request, agentUrl + '/conversations', csrf, { title: name }),
  )
  const api = API_BASE + '/api/conversations/' + chat.id
  return {
    api,
    agentId: agent.id,
    id: chat.id,
    path: '/agents/' + agent.id + '/conversations/' + chat.id,
    run: (id: string) => apiGetJson(request, api + '/runs/' + id),
    messages: () => readOwnedChatMessages(request, chat.id),
    dispose: async () => apiDeleteOk(request, agentUrl, await loginApi(request)),
  }
}

export function composer(page: Page) {
  return page.locator('textarea[data-moldy-composer-input="true"]:visible').last()
}

export async function send(page: Page, id: string, text: string) {
  const input = composer(page)
  await expect(input).toBeEnabled(ready)
  await input.fill(text)
  return waitForAgUiStart(page, () => input.press('Enter'), id)
}

export async function expectAnswer(
  page: Page,
  chat: Awaited<ReturnType<typeof createGatewayChat>>,
  runId: string,
  answer: string,
) {
  await expect.poll(() => chat.run(runId), ready).toMatchObject({ id: runId, status: 'completed' })
  await expect(page.getByText(answer, { exact: true }).last()).toBeVisible(ready)
  expect(await chat.messages()).toContainEqual(
    expect.objectContaining({ role: 'assistant', content: answer }),
  )
}
