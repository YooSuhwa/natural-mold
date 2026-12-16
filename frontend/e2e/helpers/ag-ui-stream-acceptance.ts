import type { Request, Response } from '@playwright/test'
import { z } from 'zod'

import { readAcceptance, type MoldyAgUiAcceptance } from '../../src/lib/ag-ui/moldy-agent-receipt'

const commandIdentity = z.object({
  protocolVersion: z.literal('1.0'),
  threadId: z.string(),
  runId: z.string(),
})

const CONNECTION_WAIT_SEARCH = '?connectionWait=1'

export function isAgUiRunsUrl(url: string, runsUrl: string) {
  return url === runsUrl || url === runsUrl + CONNECTION_WAIT_SEARCH
}

export function agUiRunsRoute(conversationId = '[^/]+') {
  return new RegExp(`/api/conversations/${conversationId}/ag-ui/runs(\\?connectionWait=1)?$`)
}

export function agUiCommandThread(
  request: Pick<Request, 'url' | 'method'>,
  apiBase: string,
): string | null {
  if (request.method() !== 'POST') return null
  try {
    const url = new URL(request.url())
    if (
      url.origin !== new URL(apiBase).origin ||
      url.username ||
      url.password ||
      (url.search && url.search !== CONNECTION_WAIT_SEARCH) ||
      url.hash
    )
      return null
    return /^\/api\/conversations\/([^/]+)\/ag-ui\/runs$/.exec(url.pathname)?.[1] ?? null
  } catch {
    return null
  }
}

export function agUiStreamIdentity(
  request: Pick<Request, 'method' | 'url' | 'postData'>,
  apiBase: string,
) {
  if (request.method() === 'GET') {
    const url = new URL(request.url())
    if (
      url.origin !== new URL(apiBase).origin ||
      url.username ||
      url.password ||
      url.hash ||
      request.postData()
    )
      return null
    const threadId = /^\/api\/conversations\/([^/]+)\/ag-ui\/stream$/.exec(url.pathname)?.[1]
    const runId = url.searchParams.get('runId')
    return threadId && runId?.trim() && url.searchParams.size === 1 ? { threadId, runId } : null
  }
  const threadId = agUiCommandThread(request, apiBase)
  if (!threadId) return null
  const input = commandIdentity.safeParse(JSON.parse(request.postData() ?? ''))
  return input.success && input.data.threadId === threadId && input.data.runId.trim()
    ? { threadId, runId: input.data.runId }
    : null
}

export function acceptedAgUiStream(
  status: number,
  headers: Headers,
  runId: string | undefined,
): MoldyAgUiAcceptance {
  const mediaType = headers.get('Content-Type')?.split(';')[0]?.trim().toLowerCase()
  if (status !== 200 || mediaType !== 'text/event-stream' || !runId)
    throw new Error(`The AG-UI command did not open an accepted event stream (${status}).`)
  if (headers.get('X-Run-Id') !== runId) throw new Error('Missing or mismatched public run ID.')
  const receipt = readAcceptance(headers, runId)
  if (!receipt.physicalRunId && !receipt.queue)
    throw new Error('The AG-UI command did not identify a run or queued input.')
  return receipt
}

export function hasAcceptedAgUiFetch(
  request: Pick<Request, 'url' | 'method' | 'resourceType' | 'postData' | 'redirectedFrom'>,
  response: Pick<Response, 'status' | 'headers' | 'fromServiceWorker'>,
  apiBase: string,
): boolean {
  if (request.resourceType() !== 'fetch' || response.status() !== 200) return false
  if (response.fromServiceWorker() || request.redirectedFrom()) return false
  try {
    const identity = agUiStreamIdentity(request, apiBase)
    if (!identity) return false
    const receipt = acceptedAgUiStream(
      response.status(),
      new Headers(response.headers()),
      identity.runId,
    )
    return request.method() === 'POST' || Boolean(receipt.physicalRunId)
  } catch {
    return false
  }
}
