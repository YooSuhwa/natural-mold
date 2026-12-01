import type { APIRequestContext, Locator, Page, Request, Response } from '@playwright/test'

import { API_BASE, apiGetJson, expect, isRecord } from './fixtures'
import { readAgUiAcceptance, readAgUiRunInput } from './helpers/ag-ui-run-receipt'

export type QueueItem = Record<string, unknown> & {
  readonly id: string
  readonly status: string
  readonly revision: number
  readonly run_id: string | null
  readonly client_request_id: string
}

type QueueState = Readonly<{
  paused: boolean
  items: readonly QueueItem[]
}>

type QueueSubmission = Readonly<{
  inputId: string
  runId: string | null
}>

type PersistedEnqueue = Readonly<{
  inputId: string
  responsePromise: Promise<Response>
}>

function textFromMessageContent(content: unknown): string {
  if (typeof content === 'string') return content
  if (!Array.isArray(content)) return ''
  return content
    .map((part) => {
      if (typeof part === 'string') return part
      return isRecord(part) && typeof part.text === 'string' ? part.text : ''
    })
    .filter(Boolean)
    .join('\n')
}

function messageRole(message: Record<string, unknown>): 'human' | 'assistant' | null {
  const role = typeof message.role === 'string' ? message.role : message.type
  if (role === 'user' || role === 'human') return 'human'
  if (role === 'assistant' || role === 'ai') return 'assistant'
  return null
}

export function inputHasExactHuman(value: unknown, expectedText: string): boolean {
  if (!isRecord(value) || !Array.isArray(value.messages)) return false
  return value.messages.filter(isRecord).some((message) => {
    const role = messageRole(message)
    return role === 'human' && textFromMessageContent(message.content) === expectedText
  })
}

export function runStartHasExactHuman(request: Request | undefined, expectedText: string): boolean {
  if (!request) return false
  return inputHasExactHuman(readAgUiRunInput(request), expectedText)
}

export async function expectUniqueTranscriptTurn(
  page: Page,
  expectedHuman: string,
  expectedAssistant: string,
): Promise<void> {
  const exactHumanText = page.getByText(expectedHuman, { exact: true })
  const userMessage = page
    .locator('[data-moldy-message-role="user"]')
    .filter({ has: exactHumanText })
  await expect(userMessage).toHaveCount(1)
  const userBubble = userMessage.locator('.moldy-chat-bubble-user')
  await expect(userBubble).toHaveCount(1)
  await expect(userBubble).toHaveText(expectedHuman)
  await expect(userBubble).toBeVisible()

  const exactAssistantText = page.getByText(expectedAssistant, { exact: true })
  const assistantMessage = page
    .locator('[data-moldy-message-role="assistant"]')
    .filter({ has: exactAssistantText })
  await expect(assistantMessage).toHaveCount(1)
  await expect(assistantMessage).toBeVisible()
  await expect(assistantMessage.getByText(expectedAssistant, { exact: true })).toBeVisible()
}

export function commandStrategy(request: Request): string | null {
  if (request.method() !== 'POST') return null
  const props: unknown = readAgUiRunInput(request)?.forwardedProps
  if (!isRecord(props) || !isRecord(props.moldy)) return null
  const strategy = props.moldy.strategy
  return strategy === 'enqueue' || strategy === 'interrupt' ? strategy : null
}

export async function queueState(
  request: APIRequestContext,
  conversationId: string,
): Promise<QueueState> {
  const value = await apiGetJson(
    request,
    `${API_BASE}/api/conversations/${conversationId}/run-inputs`,
  )
  if (!isRecord(value) || !Array.isArray(value.items)) {
    throw new Error('queue state did not return an item list')
  }
  return {
    paused: value.queue_paused === true,
    items: value.items.filter(isRecord) as QueueItem[],
  }
}

function queueCommand(
  request: Request,
  threadId: string,
  strategy: 'enqueue' | 'interrupt',
  text: string,
): boolean {
  const requestedThread =
    readAgUiRunInput(request, threadId)?.threadId
  return (
    requestedThread === threadId &&
    commandStrategy(request) === strategy &&
    runStartHasExactHuman(request, text)
  )
}

async function enqueueOnce(thread: Locator, text: string): Promise<void> {
  const input = thread.locator('textarea[data-moldy-composer-input="true"]')
  await input.fill(text)
  const sendAction = thread.getByRole('button', {
    name:
      /^(다음 요청으로 대기|Queue as next request)$/,
  })
  await expect(sendAction).toBeVisible()
  await expect(sendAction).toBeEnabled()
  // The composer intentionally keeps its text while awaiting the server's receipt.
  await input.press('Enter')
}

async function responseFor(command: Request): Promise<Response> {
  const response = await command.response()
  if (!response) throw new Error('The submitted queue command did not receive a response')
  return response
}

async function confirmSteer(
  thread: Locator,
  text: string,
  afterSteerArmed?: () => Promise<void>,
): Promise<void> {
  const composer = thread.locator('textarea[data-moldy-composer-input="true"]')
  await composer.fill(text)
  const steerButton = thread.locator('[data-moldy-queue-steer-new]')
  await expect(steerButton).toBeVisible({ timeout: 10_000 })
  await expect(steerButton).toBeEnabled({ timeout: 10_000 })
  await steerButton.click()
  const sendNowButton = thread.locator('[data-moldy-queue-send-now-new]')
  await expect(sendNowButton).toBeVisible()
  await afterSteerArmed?.()
  await sendNowButton.click()
}

export async function sendForStrategy(
  page: Page,
  text: string,
  strategy: 'enqueue' | 'interrupt',
  options?: { readonly afterSteerArmed?: () => Promise<void> },
): Promise<QueueSubmission> {
  const threadId = /\/conversations\/([\w-]+)\/?$/.exec(new URL(page.url()).pathname)?.[1]
  if (!threadId) throw new Error('Queue action requires a conversation page')
  const thread = page.locator(`[data-chat-selection-thread="${threadId}"]`)
  const [command] = await Promise.all([
    page.waitForRequest((req) => queueCommand(req, threadId, strategy, text)),
    strategy === 'enqueue'
      ? enqueueOnce(thread, text)
      : confirmSteer(thread, text, options?.afterSteerArmed),
  ])
  const response = await responseFor(command)
  expect(response.ok()).toBeTruthy()
  const { queue, physicalRunId } = await readAgUiAcceptance(response)
  if (!queue) throw new Error('Missing AG-UI queue input receipt')
  return { inputId: queue.inputId, runId: physicalRunId }
}

export async function beginPersistedEnqueue(
  page: Page,
  request: APIRequestContext,
  conversationId: string,
  text: string,
): Promise<PersistedEnqueue> {
  const thread = page.locator(`[data-chat-selection-thread="${conversationId}"]`)
  const [command] = await Promise.all([
    page.waitForRequest((req) => queueCommand(req, conversationId, 'enqueue', text)),
    enqueueOnce(thread, text),
  ])
  const responsePromise = responseFor(command)
  const { queue } = await readAgUiAcceptance(await responsePromise)
  if (!queue) throw new Error('Missing AG-UI queue input receipt')
  await expect
    .poll(async () =>
      (await queueState(request, conversationId)).items.find(
        (item) => item.id === queue.inputId,
      )?.status,
    )
    .toBe('pending')
  return { inputId: queue.inputId, responsePromise }
}
