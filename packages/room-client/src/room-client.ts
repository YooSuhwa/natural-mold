import { runHttpRequest, transformHttpEventStream, verifyEvents } from '@ag-ui/client'
import { defer, fromEvent, lastValueFrom, takeUntil, tap } from 'rxjs'
import { ZodError } from 'zod'
import { apiFetchResponse, ApiError } from './api-client'
import { parseApiErrorBody, throwApiError } from './api-errors'
import { anySignal, currentOrgScope, signalForOrgScope } from './org-scope-signal'
import { readRoomReceipt, roomCommandInput, type RoomCommand } from './room-command'
import {
  readRoomPage,
  RoomObservation,
  RoomReadDenied,
  RoomSnapshotRequired,
  type RoomLiveObservation,
} from './room-observation'
import type { RoomReadScope, RoomTimelineStore } from './room-store'
import { RoomServerSnapshotRequired, type RoomPage, type RoomTimelineItem } from './room-types'

function roomPath(roomId: string): string {
  return `/api/rooms/${encodeURIComponent(roomId)}`
}

function observationPath(store: RoomReadScope): string {
  const path = roomPath(store.roomId)
  return store.assignmentId ? `${path}/assignments/${encodeURIComponent(store.assignmentId)}` : path
}

class AdmissionRetry extends Error {
  constructor(
    readonly delayMs: number,
    readonly canRetain: boolean,
  ) {
    super()
  }
}

async function checkedGet(path: string, signal: AbortSignal, accept: string) {
  const response = await apiFetchResponse(path, {
    headers: { Accept: accept },
    signal,
    cache: 'no-store',
  })
  signal.throwIfAborted()
  if ([401, 403, 404].includes(response.status)) {
    void response.body?.cancel().catch(() => {})
    throw new RoomReadDenied()
  }
  if (response.status === 409) {
    const { code } = await parseApiErrorBody(response).catch(() => ({ code: null }))
    signal.throwIfAborted()
    if (code === 'AG_UI_SNAPSHOT_REQUIRED') throw new RoomServerSnapshotRequired()
    throw new RoomSnapshotRequired()
  }
  if (response.status === 429 || response.status === 503) {
    void response.body?.cancel().catch(() => {})
    const header = response.headers.get('Retry-After') ?? ''
    const delay = /^\d+$/.test(header) ? Number(header) * 1000 : Date.parse(header) - Date.now()
    throw new AdmissionRetry(
      Number.isFinite(delay) ? Math.max(0, delay) : 0,
      response.status === 429,
    )
  }
  if (!response.ok) await throwApiError(response, 'ROOM_READ_FAILED')
  requireContentType(response, accept)
  return response
}

function requireContentType(response: Response, expected: string) {
  if (response.headers.get('Content-Type')?.split(';', 1)[0]?.trim().toLowerCase() !== expected) {
    void response.body?.cancel().catch(() => {})
    throw new RoomSnapshotRequired('Unexpected room response type.')
  }
}

function verifiedStream(response: Response, signal: AbortSignal) {
  return defer(() => {
    signal.throwIfAborted()
    return transformHttpEventStream(runHttpRequest(async () => response)).pipe(
      verifyEvents(),
      takeUntil(fromEvent(signal, 'abort')),
    )
  })
}

type RoomEntryLoader = (signal: AbortSignal) => Promise<{
  page: RoomPage
  anchor?: { id: string; offset: number }
  missing?: boolean
}>

async function readRoomSnapshot(store: RoomReadScope, path: string, signal: AbortSignal) {
  const snapshot = await checkedGet(`${path}/snapshot`, signal, 'application/json')
  const page = readRoomPage(store, await snapshot.json())
  return page
}

export async function readRoomWorkData(
  roomId: string,
  query: { agentId: string; current: boolean; offset: number } | { assignmentId: string; attempt: number },
  lifetime: AbortSignal,
): Promise<unknown> {
  const resource = 'agentId' in query
    ? '/agents/' + encodeURIComponent(query.agentId) + '/assignments?' +
      new URLSearchParams({ current: String(query.current), offset: String(query.offset), limit: '10' })
    : '/assignments/' + encodeURIComponent(query.assignmentId) + '/office-record?' +
      new URLSearchParams({ attempt_no: String(query.attempt) })
  const path = roomPath(roomId) + resource
  const signal = signalForOrgScope(currentOrgScope(), path, lifetime) ?? lifetime
  const response = await retryRoomRead(() => checkedGet(path, signal, 'application/json'), signal)
  const result: unknown = await response.json()
  signal.throwIfAborted()
  return result
}

export async function readRoomAssignmentSnapshot(
  roomId: string,
  assignmentId: string,
  lifetime: AbortSignal,
) {
  const scope = { roomId, assignmentId }
  const path = observationPath(scope)
  const signal = signalForOrgScope(currentOrgScope(), path, lifetime) ?? lifetime
  const page = await retryRoomRead(() => readRoomSnapshot(scope, path, signal), signal)
  signal.throwIfAborted()
  return page
}

async function observeOnce(
  store: RoomTimelineStore,
  path: string,
  signal: AbortSignal,
  enter?: RoomEntryLoader,
  observation?: RoomLiveObservation,
) {
  let cursor = store.getSnapshot().cursor
  if (!cursor) {
    const entry = enter ? await enter(signal) : undefined
    const page = entry?.page ?? (await readRoomSnapshot(store, path, signal))
    signal.throwIfAborted()
    store.replace(page, entry)
    cursor = page.cursor
  }
  const query = new URLSearchParams({ after: cursor })
  if (observation) query.set('live_provenance', 'true')
  const response = await checkedGet(`${path}/ag-ui?${query}`, signal, 'text/event-stream')
  const receiver = new RoomObservation(store, observation)
  try {
    await lastValueFrom(
      verifiedStream(response, signal).pipe(
        tap((event) => {
          signal.throwIfAborted()
          receiver.accept(event)
        }),
      ),
      { defaultValue: undefined },
    )
  } catch (error) {
    signal.throwIfAborted()
    if (
      error instanceof RoomReadDenied ||
      error instanceof RoomSnapshotRequired ||
      error instanceof TypeError ||
      (error instanceof DOMException && error.name === 'AbortError')
    )
      throw error
    throw new RoomSnapshotRequired()
  }
}

function wait(delay: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    if (signal.aborted) return resolve()
    const done = () => {
      clearTimeout(timer)
      signal.removeEventListener('abort', done)
      resolve()
    }
    const timer = setTimeout(done, delay)
    signal.addEventListener('abort', done, { once: true })
  })
}

function waitForReadRetry(attempt: number, retryAfter: number, signal: AbortSignal) {
  const backoff = Math.min(10_000, 250 * 2 ** Math.min(attempt, 6))
  const jitter = Math.random() * backoff * 0.25
  return wait(Math.max(backoff, retryAfter) + jitter, signal)
}

async function retryRoomRead<T>(
  read: () => Promise<T>,
  signal: AbortSignal,
  onAdmissionWait?: () => void,
) {
  for (let attempt = 0; ; attempt++) {
    signal.throwIfAborted()
    try {
      return await read()
    } catch (error) {
      if (!(error instanceof AdmissionRetry) || attempt >= 5) throw error
      signal.throwIfAborted()
      onAdmissionWait?.()
      await waitForReadRetry(attempt, error.delayMs, signal)
    }
  }
}

interface ActiveReader {
  readonly lifetime: AbortController
  connection?: AbortController
}

const readers = new WeakMap<RoomTimelineStore, ActiveReader>()

/** Observe the public timeline or one expanded assignment, pinned to this org generation. */
export async function observeRoom(
  store: RoomTimelineStore,
  lifetime: AbortSignal,
  enter?: RoomEntryLoader,
  observation?: RoomLiveObservation,
): Promise<void> {
  readers.get(store)?.lifetime.abort()
  const local = new AbortController()
  const active: ActiveReader = { lifetime: local }
  readers.set(store, active)
  const path = observationPath(store)
  const scope = anySignal([lifetime, local.signal])
  const signal = signalForOrgScope(currentOrgScope(), path, scope) ?? scope
  const clear = () => {
    if (readers.get(store) === active)
      store.clear(local.signal.reason instanceof RoomReadDenied ? 'denied' : 'connecting')
  }
  signal.addEventListener('abort', clear, { once: true })
  if (signal.aborted) clear()
  let attempts = 0
  try {
    while (!signal.aborted) {
      const connection = new AbortController()
      active.connection = connection
      const cursor = store.getSnapshot().cursor
      let retryAfter = 0
      try {
        await observeOnce(store, path, anySignal([signal, connection.signal]), enter, observation)
      } catch (error) {
        if (signal.aborted) return
        if (error instanceof RoomReadDenied) {
          store.clear('denied')
          return
        }
        if (error instanceof AdmissionRetry) {
          retryAfter = error.delayMs
          const state = store.getSnapshot()
          if (!error.canRetain && (state.resetReason || state.cursor)) store.clear('retrying')
        } else if (error instanceof RoomServerSnapshotRequired) {
          store.clear('retrying', 'snapshot-required')
        } else if (
          error instanceof ZodError ||
          error instanceof RoomSnapshotRequired ||
          error instanceof SyntaxError
        ) {
          store.clear('retrying')
        } else if (error instanceof ApiError && error.status < 500) {
          store.clear('error')
          return
        } else if (!connection.signal.aborted && store.getSnapshot().resetReason) {
          store.clear('retrying')
        }
      } finally {
        connection.abort()
      }
      if (signal.aborted) return
      if (store.getSnapshot().cursor && store.getSnapshot().cursor !== cursor) attempts = 0
      store.setStatus('retrying')
      await waitForReadRetry(attempts++, retryAfter, signal)
    }
  } finally {
    signal.removeEventListener('abort', clear)
    if (readers.get(store) === active) readers.delete(store)
  }
}

export async function readRoomHistory(
  scope: RoomReadScope,
  position: { direction: 'around' | 'before' | 'after'; value: string } | null,
  lifetime: AbortSignal,
  options?: {
    firstUnread?: boolean
    readEvidence?: boolean
    limit?: number
    viewerCursor?: string
    onAdmissionWait?: () => void
  },
) {
  if (scope.assignmentId)
    throw new RoomSnapshotRequired('Assignment scope cannot read room history.')
  const path = roomPath(scope.roomId)
  const signal = signalForOrgScope(currentOrgScope(), path, lifetime) ?? lifetime
  const query = new URLSearchParams()
  if (scope.threadId) query.set('thread', scope.threadId)
  if (position) query.set(position.direction, position.value)
  if (options?.firstUnread) query.set('first_unread', 'true')
  query.set('bidirectional', 'true')
  if (options?.readEvidence) query.set('read_evidence', 'true')
  if (options?.limit) query.set('limit', String(options.limit))
  if (options?.viewerCursor) query.set('viewer_cursor', options.viewerCursor)
  const read = async () => {
    signal.throwIfAborted()
    const response = await checkedGet(`${path}/history?${query}`, signal, 'application/json')
    const page = readRoomPage(scope, await response.json())
    signal.throwIfAborted()
    return page
  }
  return options?.onAdmissionWait
    ? retryRoomRead(read, signal, options.onAdmissionWait)
    : read()
}

type ReadAction = { markAll: true } | { observed: { messageId: string; proof: string }[] }

export async function reportRoomRead(
  scope: RoomReadScope,
  window: string,
  action: ReadAction,
  lifetime: AbortSignal,
) {
  if (scope.assignmentId || ('markAll' in action && scope.threadId))
    throw new RoomSnapshotRequired('Invalid room read scope.')
  const path = roomPath(scope.roomId) + '/read'
  const signal = signalForOrgScope(currentOrgScope(), path, lifetime) ?? lifetime
  const response = await apiFetchResponse(path, {
    method: 'POST',
    body: JSON.stringify({ window, threadId: scope.threadId, ...action }),
    cache: 'no-store',
    signal,
  })
  signal.throwIfAborted()
  if (!response.ok) await throwApiError(response, 'ROOM_READ_FAILED')
  if (response.status !== 204) throw new RoomSnapshotRequired('Unexpected read receipt.')
}

/** Page reads never change the live resume cursor, even while new messages arrive. */
export async function loadOlderRoomMessages(
  store: RoomTimelineStore,
  lifetime: AbortSignal,
  direction: 'before' | 'after' = 'before',
): Promise<void> {
  const initial = store.getSnapshot()
  const cursor = direction === 'before' ? 'nextCursor' : 'afterCursor'
  const position = initial[cursor]
  if (!position || store.assignmentId) return
  const path = observationPath(store)
  const active = readers.get(store)
  const local = active ? anySignal([lifetime, active.lifetime.signal]) : lifetime
  const signal = signalForOrgScope(currentOrgScope(), path, local) ?? local
  const stillCurrent = () =>
    !signal.aborted &&
    store.getSnapshot().resetGeneration === initial.resetGeneration &&
    store.getSnapshot()[cursor] === position
  try {
    const page = await retryRoomRead(
      async () => stillCurrent()
        ? readRoomHistory(store, { direction, value: position }, signal)
        : undefined,
      signal,
    )
    if (page && stillCurrent()) {
      if (direction === 'before') store.prepend(page)
      else store.append(page)
    }
  } catch (error) {
    if (!stillCurrent()) return
    if (error instanceof RoomReadDenied) {
      if (active) active.lifetime.abort(error)
      else store.clear('denied')
    } else if (error instanceof RoomSnapshotRequired || error instanceof ZodError) {
      store.clear(
        'retrying',
        error instanceof RoomServerSnapshotRequired ? 'snapshot-required' : undefined,
      )
      active?.connection?.abort()
    } else {
      throw error
    }
  }
}

export async function submitRoomCommand(
  roomId: string,
  command: RoomCommand,
  clientRequestId: string,
  signal?: AbortSignal,
) {
  const input = roomCommandInput(roomId, command, clientRequestId)
  const path = `${roomPath(roomId)}/commands`
  const reader = new AbortController()
  const local = signal ? anySignal([signal, reader.signal]) : reader.signal
  const scoped = signalForOrgScope(currentOrgScope(), path, local) ?? local
  try {
    const response = await apiFetchResponse(path, {
      method: 'POST',
      headers: { Accept: 'text/event-stream' },
      body: JSON.stringify(input),
      cache: 'no-store',
      signal: scoped,
    })
    scoped.throwIfAborted()
    if (!response.ok) await throwApiError(response, 'ROOM_COMMAND_FAILED')
    requireContentType(response, 'text/event-stream')
    const receipt = await readRoomReceipt(
      verifiedStream(response, scoped),
      roomId,
      command,
      clientRequestId,
    )
    scoped.throwIfAborted()
    return receipt
  } finally {
    reader.abort()
  }
}

/** An inline action reads one current detail snapshot without opening a second observation. */
export async function loadRoomInlineWait(
  roomId: string,
  assignmentId: string,
  waitId: string,
  version: number,
  lifetime: AbortSignal,
): Promise<RoomTimelineItem | null> {
  try {
    const page = await readRoomAssignmentSnapshot(roomId, assignmentId, lifetime)
    if (
      !page.assignments.some(
        (assignment) => assignment.id === assignmentId && assignment.detailAllowed,
      )
    ) {
      return null
    }
    return (
      page.items.find(
        (item) =>
          item.kind === 'wait' &&
          item.id === waitId &&
          item.assignmentId === assignmentId &&
          item.status === 'pending' &&
          item.version === version &&
          item.canDecide === true &&
          (item.answer !== undefined || item.approval !== undefined),
      ) ?? null
    )
  } catch (error) {
    lifetime.throwIfAborted()
    if (error instanceof RoomReadDenied) return null
    throw error
  }
}
