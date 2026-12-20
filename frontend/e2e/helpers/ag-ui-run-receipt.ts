import type { RunAgentInput } from '@ag-ui/core'
import { RunAgentInputSchema } from '@ag-ui/core/schemas'
import type { APIRequestContext, Page, Request, Response } from '@playwright/test'

import {
  QUEUE_RECEIPT_MEDIA_TYPE,
  readAcceptance,
  type MoldyAgUiAcceptance,
} from '../../src/lib/ag-ui/moldy-agent-receipt'
import { newWebCommandId } from '../../src/lib/ag-ui/web-command-id'
import { API_BASE, apiGetJson, expect, isRecord } from '../fixtures'
import { acceptedAgUiStream, agUiCommandThread } from './ag-ui-stream-acceptance'

type RunRequest = Pick<Request, 'url' | 'method' | 'postData'>
type RunResponse = Pick<Response, 'status' | 'allHeaders'> & { request(): RunRequest }

export function fixtureRunInput(
  conversationId: string,
  text: string,
  forwardedProps: Record<string, unknown> = {},
): RunAgentInput {
  const runId = newWebCommandId()
  return {
    threadId: conversationId,
    runId,
    protocolVersion: '1.0',
    state: {},
    messages: [{ role: 'user', id: runId, content: text }],
    tools: [],
    context: [],
    forwardedProps,
  }
}

export function readAgUiRunInput(req: RunRequest, conversationId?: string): RunAgentInput | null {
  const thread = agUiCommandThread(req, API_BASE)
  if (!thread || (conversationId !== undefined && thread !== conversationId)) return null
  const body = req.postData()
  if (!body) return null
  let value: unknown
  try {
    value = JSON.parse(body)
  } catch {
    return null
  }
  if (!isRecord(value) || value.protocolVersion !== '1.0') return null
  const parsed = RunAgentInputSchema.safeParse(value)
  if (!parsed.success) return null
  const input = parsed.data
  return input.threadId === thread && input.runId.trim() ? input : null
}

export async function readAgUiAcceptance(response: RunResponse): Promise<MoldyAgUiAcceptance> {
  const input = readAgUiRunInput(response.request())
  const headers = new Headers(await response.allHeaders())
  if (
    input &&
    response.status() === 200 &&
    headers.get('Content-Type')?.split(';')[0] === QUEUE_RECEIPT_MEDIA_TYPE &&
    headers.get('X-Run-Id') === input.runId
  ) {
    const receipt = readAcceptance(headers, input.runId)
    if (receipt.queue) return receipt
  }
  return acceptedAgUiStream(response.status(), headers, input?.runId)
}

export async function acceptedPhysicalRun(
  request: APIRequestContext,
  response: Response,
): Promise<string> {
  const acceptance = await readAgUiAcceptance(response)
  if (acceptance.physicalRunId) return acceptance.physicalRunId
  const input = readAgUiRunInput(response.request())
  if (!input || !acceptance.queue) throw new Error('Missing AG-UI queued input.')
  const inputId = acceptance.queue.inputId
  let runId = ''
  await expect
    .poll(
      async () => {
        const listing = await apiGetJson(
          request,
          `${API_BASE}/api/conversations/${input.threadId}/run-inputs`,
        )
        if (!isRecord(listing) || !Array.isArray(listing.items)) return null
        const row = listing.items.find((item: unknown) => isRecord(item) && item.id === inputId)
        if (
          !isRecord(row) ||
          row.conversation_id !== input.threadId ||
          typeof row.run_id !== 'string'
        )
          return null
        runId = row.run_id
        return runId
      },
      { timeout: 45_000 },
    )
    .toBeTruthy()
  return runId
}

export async function waitForAgUiStart(
  page: Page,
  action: () => Promise<void>,
  conversationId?: string,
): Promise<{ conversationId: string; runId: string; request: Request }> {
  const [response] = await Promise.all([
    page.waitForResponse(
      (response) => {
        const input = readAgUiRunInput(response.request(), conversationId)
        if (!input || input.resume?.length) return false
        const controls = input.forwardedProps?.moldy
        const operation = isRecord(controls) ? controls.operation : undefined
        return (
          operation === 'retry' ||
          operation === 'regenerate' ||
          input.messages.at(-1)?.role === 'user'
        )
      },
      { timeout: 45_000 },
    ),
    action(),
  ])
  const input = readAgUiRunInput(response.request())
  if (!input) throw new Error('Missing accepted AG-UI command')
  return {
    conversationId: input.threadId,
    runId: await acceptedPhysicalRun(page.request, response),
    request: response.request(),
  }
}
