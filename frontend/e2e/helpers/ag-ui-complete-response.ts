import { randomUUID } from 'node:crypto'
import { EventType } from '@ag-ui/core'
import type { Page, Request, Response } from '@playwright/test'

import { observeCompletedAgUiResponseReads } from './ag-ui-complete-response-reader'
import { acceptedAgUiStream, agUiStreamIdentity } from './ag-ui-stream-acceptance'

interface CommandObservation {
  readonly request: Request
  readonly runId: string
  readonly threadId: string
  readonly document: string
  physicalReceipt?: string
  completedPhysical?: string
  detachedPhysical?: string
  failedPhysical?: string
  stalePhysical?: string
  cancelledTerminal?: boolean
  stop?: { headersReceived: boolean; matchesRun: boolean }
  invalid: boolean
}

function boundedId(value: unknown): value is string {
  return typeof value === 'string' && value.length <= 512 && value.trim().length > 0
}

function commandKey(threadId: string, runId: string, attach: boolean) {
  return JSON.stringify([threadId, runId, attach])
}

export async function installCompletedAgUiResponseObserver(page: Page, apiBase: string) {
  const secret = randomUUID()
  const binding = '__moldyCompleteResponse_' + randomUUID().replaceAll('-', '')
  const documents = new Set<string>()
  const commands = new Map<string, CommandObservation>()
  const byRequest = new WeakMap<Request, CommandObservation>()
  const stops = new WeakMap<Request, CommandObservation>()
  const completed = new WeakSet<Request>()
  let activeDocument: string | undefined
  let disposed = false

  function update(item: CommandObservation) {
    if (
      !item.invalid &&
      item.physicalReceipt &&
      item.physicalReceipt === item.completedPhysical &&
      (!item.cancelledTerminal || item.stop?.matchesRun)
    )
      completed.add(item.request)
    else completed.delete(item.request)
  }

  function onRequest(request: Request) {
    if (
      !activeDocument ||
      request.resourceType() !== 'fetch' ||
      request.redirectedFrom() ||
      request.serviceWorker()
    )
      return
    try {
      if (request.frame() !== page.mainFrame()) return
      const identity = agUiStreamIdentity(request, apiBase)
      if (!identity) {
        if (request.method() !== 'POST') return
        const url = new URL(request.url())
        if (
          url.origin !== new URL(apiBase).origin ||
          url.search ||
          url.hash ||
          url.username ||
          url.password
        )
          return
        const stop = /^\/api\/conversations\/([^/]+)\/runs\/([^/]+)\/cancel$/.exec(url.pathname)
        if (
          !stop ||
          request.postData() ||
          !new Headers(request.headers()).get('X-CSRF-Token')?.trim()
        )
          return
        const owners = [...commands.values()].filter(
          (item) =>
            item.threadId === stop[1] &&
            item.physicalReceipt === stop[2] &&
            !item.invalid &&
            !item.cancelledTerminal &&
            !item.completedPhysical,
        )
        if (owners.length === 1 && !owners[0].stop) {
          const owner = owners[0]
          owner.stop = { headersReceived: false, matchesRun: false }
          stops.set(request, owner)
        }
        return
      }
      const { threadId, runId } = identity
      if (!boundedId(runId)) return
      const key = commandKey(threadId, runId, request.method() === 'GET')
      const previous = commands.get(key)
      if (previous) {
        previous.invalid = true
        completed.delete(previous.request)
        return
      }
      const item: CommandObservation = {
        request,
        runId,
        threadId,
        document: activeDocument,
        invalid: false,
      }
      commands.set(key, item)
      byRequest.set(request, item)
    } catch {}
  }

  async function verifyStop(response: Response, item: CommandObservation) {
    const stop = item.stop
    if (!stop || item.document !== activeDocument || item.invalid || item.cancelledTerminal) return
    const headers = new Headers(response.headers())
    if (
      response.status() !== 200 ||
      response.fromServiceWorker() ||
      response.url() !== response.request().url() ||
      headers.get('content-type')?.split(';')[0]?.trim().toLowerCase() !== 'application/json'
    )
      return
    stop.headersReceived = true
    try {
      const result: unknown = await response.json()
      if (disposed || item.document !== activeDocument || !result || typeof result !== 'object')
        return
      stop.matchesRun =
        'id' in result &&
        result.id === item.physicalReceipt &&
        'conversation_id' in result &&
        result.conversation_id === item.threadId &&
        'status' in result &&
        (result.status === 'canceling' || result.status === 'canceled')
      update(item)
    } catch {}
  }

  function onResponse(response: Response) {
    const stopOwner = stops.get(response.request())
    if (stopOwner) {
      void verifyStop(response, stopOwner)
      return
    }
    const item = byRequest.get(response.request())
    if (!item || item.invalid || item.document !== activeDocument) return
    try {
      if (response.fromServiceWorker() || response.url() !== item.request.url()) {
        item.invalid = true
      } else {
        const receipt = acceptedAgUiStream(
          response.status(),
          new Headers(response.headers()),
          item.runId,
        )
        if (boundedId(receipt.physicalRunId)) item.physicalReceipt = receipt.physicalRunId
        else item.invalid = true
      }
    } catch {
      item.invalid = true
    }
    update(item)
  }

  await page.exposeBinding(binding, (source, value: unknown) => {
    if (
      disposed ||
      source.page !== page ||
      source.frame !== page.mainFrame() ||
      !value ||
      typeof value !== 'object'
    )
      return
    const signal = value as Record<string, unknown>
    if (signal.secret !== secret || !boundedId(signal.document)) return
    if (signal.kind === 'document') {
      if (documents.has(signal.document)) return
      documents.add(signal.document)
      activeDocument = signal.document
      commands.clear()
      return
    }
    if (activeDocument !== signal.document) return
    if (signal.kind === 'closed') {
      activeDocument = undefined
      commands.clear()
      return
    }
    if (
      ![
        'invalid',
        'detached',
        'eof',
        'cancelled-terminal',
        'cancelled-eof',
        'stale-eof',
        'failed-eof',
      ].includes(String(signal.kind)) ||
      !boundedId(signal.threadId) ||
      !boundedId(signal.runId) ||
      !boundedId(signal.physicalRunId)
    )
      return
    const item = commands.get(commandKey(signal.threadId, signal.runId, signal.attach === true))
    if (!item) return
    if (item.detachedPhysical) {
      item.invalid = true
    } else if (signal.kind === 'detached') {
      if (
        item.request.method() !== 'POST' ||
        item.completedPhysical ||
        item.failedPhysical ||
        item.cancelledTerminal
      )
        item.invalid = true
      else item.detachedPhysical = signal.physicalRunId
    } else if (signal.kind === 'failed-eof') {
      if (
        item.completedPhysical ||
        item.stalePhysical ||
        item.cancelledTerminal ||
        item.failedPhysical
      )
        item.invalid = true
      else item.failedPhysical = signal.physicalRunId
    } else if (item.failedPhysical) {
      item.invalid = true
    } else if (signal.kind === 'stale-eof') {
      if (
        item.request.method() !== 'GET' ||
        item.stalePhysical ||
        item.completedPhysical ||
        item.cancelledTerminal
      )
        item.invalid = true
      else item.stalePhysical = signal.physicalRunId
    } else if (item.stalePhysical) {
      item.invalid = true
    } else if (signal.kind === 'cancelled-terminal') {
      if (
        !item.stop?.headersReceived ||
        item.physicalReceipt !== signal.physicalRunId ||
        item.completedPhysical ||
        item.cancelledTerminal
      )
        item.invalid = true
      item.cancelledTerminal = true
    } else if (
      signal.kind === 'invalid' ||
      (signal.kind === 'cancelled-eof' && !item.cancelledTerminal) ||
      (signal.kind === 'eof' && item.cancelledTerminal)
    )
      item.invalid = true
    else if (item.completedPhysical && item.completedPhysical !== signal.physicalRunId)
      item.invalid = true
    else item.completedPhysical = signal.physicalRunId
    update(item)
  })
  await page.addInitScript(observeCompletedAgUiResponseReads, {
    origin: new URL(apiBase).origin,
    binding,
    secret,
    eventTypes: Object.values(EventType),
  })
  page.on('request', onRequest)
  page.on('response', onResponse)
  return {
    hasCompleted: (request: Request) => !disposed && completed.has(request),
    confirmRestoredRun(request: Request, snapshot: unknown) {
      const item = byRequest.get(request)
      if (
        disposed ||
        !item ||
        item.invalid ||
        item.document !== activeDocument ||
        item.stop ||
        item.failedPhysical ||
        item.cancelledTerminal ||
        request.method() !== 'POST' ||
        request.failure()?.errorText !== 'net::ERR_ABORTED' ||
        !item.physicalReceipt ||
        item.detachedPhysical !== item.physicalReceipt ||
        !snapshot ||
        typeof snapshot !== 'object' ||
        !('threadId' in snapshot && snapshot.threadId === item.threadId) ||
        !('runId' in snapshot && snapshot.runId === item.runId) ||
        !('runStatus' in snapshot && snapshot.runStatus === 'completed') ||
        !('activeRunId' in snapshot && snapshot.activeRunId === null) ||
        !(
          'selectedPhysicalRunId' in snapshot &&
          snapshot.selectedPhysicalRunId === item.physicalReceipt
        ) ||
        !(
          'latestPhysicalRunId' in snapshot && snapshot.latestPhysicalRunId === item.physicalReceipt
        )
      )
        return false
      return true
    },
    confirmFailedStream(threadId: string, runId: string, physicalRunId: string) {
      const items = [false, true].map((attach) => commands.get(commandKey(threadId, runId, attach)))
      const failed = items.filter(
        (item) =>
          item &&
          !disposed &&
          !item.invalid &&
          item.document === activeDocument &&
          item.physicalReceipt === physicalRunId &&
          item.failedPhysical === physicalRunId,
      )
      for (const item of failed) if (item) completed.add(item.request)
      return failed.length > 0
    },
    confirmStaleReattachment(threadId: string, runId: string, physicalRunId: string) {
      const item = commands.get(commandKey(threadId, runId, true))
      if (
        disposed ||
        !item ||
        item.invalid ||
        item.document !== activeDocument ||
        item.physicalReceipt !== physicalRunId ||
        item.stalePhysical !== physicalRunId
      )
        return false
      completed.add(item.request)
      return true
    },
    dispose() {
      disposed = true
      commands.clear()
      documents.clear()
      page.off('request', onRequest)
      page.off('response', onResponse)
    },
  }
}
