import { beforeEach, describe, expect, it, vi } from 'vitest'

import en from '../../../../messages/en.json'
import ko from '../../../../messages/ko.json'
import { ApiError } from '@/lib/api/errors'
import { parseWireChatSnapshot } from '@/lib/ag-ui/chat-history-types'
import { queuedInput } from '@/lib/chat/message-queue/__tests__/server-message-queue-test-fixtures'

import {
  awaitsOtherSlotsFor,
  connectionHeldInputIds,
  connectionWaitEnding,
  connectionWaitStatus,
  parseConnectionWaitResponse,
  parseConnectionWaitStart,
  returnsConnectionWaitText,
  type ConnectionWaitUpdate,
} from '../connection-wait'
import { createConnectionWaitStore, type ConnectionWaitCallbacks } from '../connection-wait-store'
import { connectionRequirement, wireRequirement } from './connection-requirement-fixtures'

const threadId = 'conversation-1'
const waitId = '6f1f2d1c-7a39-4f43-9a63-0f6d3c6a1b11'
const runId = '0b8f8f61-3c3f-4a51-8f0a-2d9e6c1b7a22'
const oauth = wireRequirement({}, { kind: 'oauth', credential_id: 'cred-1' })

function restWait(overrides: Record<string, unknown> = {}) {
  return {
    wait_id: waitId,
    target_kind: 'input',
    status: 'waiting',
    continuation: null,
    last_outcome: null,
    continuation_run_id: null,
    requirements: [oauth],
    expires_at: '2026-12-13T09:00:00Z',
    input_text: null,
    check_requested: false,
    ...overrides,
  }
}

function snapshotWait(overrides: Record<string, unknown> = {}) {
  return {
    waitId,
    targetKind: 'input',
    status: 'waiting',
    continuation: null,
    lastOutcome: null,
    sourceRunId: null,
    inputId: 'input-1',
    continuationRunId: null,
    requirements: [oauth],
    checkRequested: false,
    ...overrides,
  }
}

const envelope = {
  threadId,
  protocolVersion: '1.0',
  projectionVersion: '1',
  messages: [],
  messageLinks: [],
  subagents: [],
  interrupts: [],
  todos: [],
}

describe('connection wait shapes from the backend (2-7)', () => {
  it('reads the GET, check, and cancel body of the wait API', () => {
    expect(parseConnectionWaitResponse(restWait())).toEqual({
      waitId,
      targetKind: 'input',
      status: 'waiting',
      continuation: null,
      lastOutcome: null,
      continuationRunId: null,
      requirements: [connectionRequirement({}, { kind: 'oauth', credential_id: 'cred-1' })],
      inputText: null,
      checkRequested: false,
    })
    expect(
      parseConnectionWaitResponse(
        restWait({
          target_kind: 'retry',
          status: 'released',
          continuation: 'retry_submitted',
          continuation_run_id: runId,
        }),
      ),
    ).toMatchObject({
      targetKind: 'retry',
      status: 'released',
      continuation: 'retry_submitted',
      continuationRunId: runId,
    })
    expect(
      parseConnectionWaitResponse(
        restWait({ status: 'canceled', input_text: '이번 주 일정 정리' }),
      ),
    ).toMatchObject({ status: 'canceled', inputText: '이번 주 일정 정리' })
    expect(parseConnectionWaitResponse(restWait({ input_text: '' })).inputText).toBeNull()
    expect(parseConnectionWaitResponse(restWait({ requirements: [] })).requirements).toEqual([])
    expect(() => parseConnectionWaitResponse(restWait({ wait_id: undefined }))).toThrow()
    expect(() => parseConnectionWaitResponse(restWait({ status: 'rolled_back' }))).toThrow()
  })

  it('reads whether a check was ever requested, and reads an older server as no request (2-5)', () => {
    expect(parseConnectionWaitResponse(restWait({ check_requested: true })).checkRequested).toBe(
      true,
    )
    expect(
      parseConnectionWaitResponse(restWait({ check_requested: undefined })).checkRequested,
    ).toBe(false)
    expect(parseConnectionWaitResponse(restWait({ check_requested: 'yes' })).checkRequested).toBe(
      false,
    )
    const read = (checkRequested: unknown) =>
      parseWireChatSnapshot(
        { ...envelope, connectionWaits: [snapshotWait({ checkRequested })] },
        threadId,
      ).connectionWaits.map((wait) => wait.checkRequested)
    expect(read(true)).toEqual([true])
    expect(read(false)).toEqual([false])
    expect(read(undefined)).toEqual([false])
    expect(read(1)).toEqual([false])
  })

  it('keeps each recorded last_outcome from GET and from the snapshot (2-A27)', () => {
    for (const outcome of ['unresolved', 'check_unavailable', 'continue_unavailable']) {
      expect(parseConnectionWaitResponse(restWait({ last_outcome: outcome })).lastOutcome).toBe(
        outcome,
      )
      const snapshot = parseWireChatSnapshot(
        { ...envelope, connectionWaits: [snapshotWait({ lastOutcome: outcome })] },
        threadId,
      )
      expect(snapshot.connectionWaits.map((wait) => wait.lastOutcome)).toEqual([outcome])
    }
    expect(parseConnectionWaitResponse(restWait({ last_outcome: 'later' })).lastOutcome).toBeNull()
  })

  it('reads the snapshot connectionWaits, drops broken items, and treats a missing key as none', () => {
    const retry = snapshotWait({
      waitId: 'wait-retry',
      targetKind: 'retry',
      status: 'superseded',
      sourceRunId: runId,
      inputId: 'input-failed',
    })
    const snapshot = parseWireChatSnapshot(
      { ...envelope, connectionWaits: [snapshotWait(), retry, { waitId: 'broken' }] },
      threadId,
    )
    expect(snapshot.connectionWaits).toEqual([
      {
        waitId,
        targetKind: 'input',
        status: 'waiting',
        continuation: null,
        lastOutcome: null,
        sourceRunId: null,
        inputId: 'input-1',
        continuationRunId: null,
        requirements: [connectionRequirement({}, { kind: 'oauth', credential_id: 'cred-1' })],
        checkRequested: false,
        slots: [],
      },
      expect.objectContaining({
        waitId: 'wait-retry',
        targetKind: 'retry',
        status: 'superseded',
        sourceRunId: runId,
      }),
    ])
    expect(parseWireChatSnapshot(envelope, threadId).connectionWaits).toEqual([])
    expect(
      parseWireChatSnapshot({ ...envelope, connectionWaits: 'broken' }, threadId).connectionWaits,
    ).toEqual([])
  })

  it('reads the 200 start body of a waiting send', () => {
    expect(
      parseConnectionWaitStart({
        inputId: 'input-1',
        connectionWait: { waitId, requirements: [oauth] },
      }),
    ).toEqual({
      inputId: 'input-1',
      waitId,
      requirements: [connectionRequirement({}, { kind: 'oauth', credential_id: 'cred-1' })],
    })
    expect(parseConnectionWaitStart({ inputId: 'input-1' })).toBeNull()
    expect(parseConnectionWaitStart({ inputId: 'input-1', connectionWait: {} })).toBeNull()
  })

  it('accepts the queue item connection_wait and its absence', async () => {
    const { conversationRunInputsApi } = await import('@/lib/api/conversation-run-inputs')
    const fetchSpy = vi.fn(async () =>
      Response.json({
        queue_paused: false,
        items: [
          { ...queuedInput(), connection_wait: { wait_id: waitId, status: 'waiting' } },
          { ...queuedInput({ id: 'input-2', position: 2 }), connection_wait: null },
          queuedInput({ id: 'input-3', position: 3 }),
        ],
      }),
    )
    vi.stubGlobal('fetch', fetchSpy)
    try {
      const list = await conversationRunInputsApi.list(threadId)
      expect(list.items.map((item) => item.connection_wait ?? null)).toEqual([
        { wait_id: waitId, status: 'waiting' },
        null,
        null,
      ])
    } finally {
      vi.unstubAllGlobals()
    }
  })
})

describe('connection wait copy keys (2-7)', () => {
  const owner = connectionRequirement(
    { reason: 'owner_repair', fixable_by: 'owner' },
    { kind: 'notify_owner', owner_notified: true },
  )
  const binding = connectionRequirement()
  const oauthItem = connectionRequirement({}, { kind: 'oauth', credential_id: 'cred-1' })
  const waiting = (
    lastOutcome: ConnectionWaitUpdate['lastOutcome'],
    requirements = [oauthItem],
    checkRequested = true,
  ) =>
    ({ status: 'waiting', lastOutcome, continuation: null, requirements, checkRequested }) as const

  it('picks a different copy for each recorded outcome (2-A27)', () => {
    expect(connectionWaitStatus(waiting('unresolved'))).toBe('checkFailedOauth')
    expect(connectionWaitStatus(waiting('unresolved', [binding]))).toBe('checkFailedSetup')
    expect(connectionWaitStatus(waiting('unresolved', [owner]))).toBe('checkFailedOwner')
    expect(connectionWaitStatus(waiting('check_unavailable'))).toBe('checkUnavailable')
    expect(connectionWaitStatus(waiting('continue_unavailable'))).toBe('continueUnavailable')
    expect(connectionWaitStatus(waiting(null))).toBeNull()
  })

  it('does not call the first server check a failed check while no check was requested (2-5)', () => {
    expect(connectionWaitStatus(waiting('unresolved', [oauthItem], false))).toBeNull()
    expect(connectionWaitStatus(waiting('check_unavailable', [oauthItem], false))).toBe(
      'checkUnavailable',
    )
    expect(connectionWaitStatus(waiting('continue_unavailable', [oauthItem], false))).toBe(
      'continueUnavailable',
    )
  })

  it('shows progress for verifying, continuing, and released waits', () => {
    const base = {
      lastOutcome: null,
      continuation: null,
      requirements: [oauthItem],
      checkRequested: false,
    }
    expect(connectionWaitStatus({ ...base, status: 'verifying' })).toBe('checking')
    expect(connectionWaitStatus({ ...base, status: 'continuing' })).toBe('connected')
    expect(connectionWaitStatus({ ...base, status: 'released' })).toBe('connected')
    expect(
      connectionWaitStatus({ ...base, status: 'released', continuation: 'awaiting_other_slots' }),
    ).toBe('otherSlots')
  })

  it('names how each wait ended', () => {
    const end = (
      targetKind: 'input' | 'retry' | 'checkpoint',
      status: string,
      continuation: string | null = null,
    ) =>
      connectionWaitEnding({ targetKind, status, continuation } as Parameters<
        typeof connectionWaitEnding
      >[0])
    expect(end('input', 'canceled')).toBe('canceled')
    expect(end('retry', 'canceled')).toBe('canceled')
    expect(end('checkpoint', 'canceled')).toBeNull()
    expect(end('input', 'expired')).toBe('expiredInput')
    expect(end('retry', 'expired')).toBe('expiredRun')
    expect(end('checkpoint', 'expired')).toBe('expiredRun')
    expect(end('input', 'superseded')).toBe('supersededInput')
    expect(end('retry', 'superseded')).toBe('supersededRetry')
    expect(end('checkpoint', 'superseded')).toBeNull()
    expect(end('input', 'waiting')).toBeNull()
    expect(end('input', 'released')).toBeNull()
    expect(end('retry', 'superseded', 'retry_submitted')).toBeNull()
  })

  it('says another request went first only once the retry wait’s failed run is no longer the latest failure (2-A22)', () => {
    const retry = {
      targetKind: 'retry',
      status: 'superseded',
      continuation: null,
      sourceRunId: runId,
    } as const
    expect(connectionWaitEnding(retry, runId)).toBe('superseded')
    expect(connectionWaitEnding(retry, 'run-later')).toBe('supersededRetry')
    expect(connectionWaitEnding(retry, null)).toBe('supersededRetry')
    expect(connectionWaitEnding({ ...retry, continuation: 'retry_submitted' }, runId)).toBeNull()
  })

  it('gives the text back for a retry wait another request overtook, not for one the user retried (2-A20h, 2-A22)', () => {
    const back = (status: string, continuation: string | null) =>
      returnsConnectionWaitText({ targetKind: 'retry', status, continuation } as Parameters<
        typeof returnsConnectionWaitText
      >[0])
    expect(back('superseded', null)).toBe(true)
    expect(back('superseded', 'retry_submitted')).toBe(false)
    expect(back('released', 'retry_submitted')).toBe(false)
    expect(back('canceled', null)).toBe(false)
  })
})

describe('queue items held behind a connection wait (2-4, 2-7)', () => {
  const waitingInput = queuedInput({
    id: 'waiting',
    position: 2,
    connection_wait: { wait_id: waitId, status: 'waiting' },
  })

  it('holds the waiting input and what the queue would claim after it', () => {
    const items = [
      queuedInput({ id: 'before', position: 1 }),
      waitingInput,
      queuedInput({ id: 'after', position: 3 }),
      queuedInput({ id: 'interrupt', position: 4, priority: 50 }),
      queuedInput({ id: 'goal', position: 0, source: 'goal_followup' }),
      queuedInput({ id: 'claimed', position: 5, status: 'claimed', run_id: runId }),
    ]
    expect([...connectionHeldInputIds(items)].sort()).toEqual(['after', 'goal', 'waiting'])
  })

  it('holds nothing once the wait is no longer active', () => {
    const released = { ...waitingInput, connection_wait: { wait_id: waitId, status: 'released' } }
    expect(connectionHeldInputIds([released, queuedInput({ id: 'after', position: 3 })]).size).toBe(
      0,
    )
  })

  it('holds what the queue would claim after a failed input whose retry wait is active (2-4)', () => {
    const items = [
      queuedInput({ id: 'interrupt', position: 4, priority: 50 }),
      queuedInput({ id: 'failed', position: 2, status: 'failed', run_id: runId }),
      queuedInput({ id: 'after', position: 3 }),
      queuedInput({ id: 'goal', position: 0, source: 'goal_followup' }),
    ]
    const retry = { waitId: 'wait-retry', targetKind: 'retry', inputId: 'failed' } as const
    expect(connectionHeldInputIds(items).size).toBe(0)
    expect([...connectionHeldInputIds(items, [{ ...retry, status: 'waiting' }])].sort()).toEqual([
      'after',
      'goal',
    ])
    expect(connectionHeldInputIds(items, [{ ...retry, status: 'superseded' }]).size).toBe(0)
  })

  it('lets the queue go once the tracked wait ended, even if the queue list still shows it active', () => {
    const items = [waitingInput, queuedInput({ id: 'after', position: 3 })]
    expect(connectionHeldInputIds(items).size).toBe(2)
    expect(
      connectionHeldInputIds(items, [
        { waitId, targetKind: 'input', status: 'released', inputId: 'waiting' },
      ]).size,
    ).toBe(0)
  })
})

describe('connection wait store', () => {
  beforeEach(() => window.localStorage.clear())
  type Reply = () => Promise<ConnectionWaitUpdate>
  function setup(get: Reply = async () => parseConnectionWaitResponse(restWait())) {
    const api = { get: vi.fn(get), check: vi.fn(get), cancel: vi.fn(get) }
    const callbacks = {
      onEnded: vi.fn<ConnectionWaitCallbacks['onEnded']>(),
      onGone: vi.fn<ConnectionWaitCallbacks['onGone']>(),
      restoreText: vi.fn<ConnectionWaitCallbacks['restoreText']>(() => ({ kind: 'restored' })),
    }
    const store = createConnectionWaitStore(threadId, () => callbacks, api)
    return { api, callbacks, store }
  }
  const reply = (overrides: Record<string, unknown>) => async () =>
    parseConnectionWaitResponse(restWait(overrides))
  const snapshotItem = (overrides: Record<string, unknown> = {}) =>
    parseWireChatSnapshot({ ...envelope, connectionWaits: [snapshotWait(overrides)] }, threadId)
      .connectionWaits

  it('never brings an ended wait back to active', async () => {
    const { store } = setup()
    store.sync(snapshotItem({ status: 'expired' }))
    await store.refresh(waitId)
    expect(store.getSnapshot()[0].status).toBe('expired')
  })

  it('reports an ended wait once, and only if it was seen active', async () => {
    const { callbacks, store } = setup(reply({ status: 'released' }))
    store.sync(snapshotItem())
    await store.refresh(waitId)
    await store.refresh(waitId)
    store.sync(snapshotItem({ status: 'released' }))
    expect(callbacks.onEnded).toHaveBeenCalledOnce()

    const reloaded = setup(reply({ status: 'released' }))
    reloaded.store.sync(snapshotItem({ status: 'released' }))
    expect(reloaded.callbacks.onEnded).not.toHaveBeenCalled()
  })

  it('reads the text of an ended input wait once and offers it once', async () => {
    const text = '이번 주 일정 정리'
    const { api, callbacks, store } = setup(reply({ status: 'expired', input_text: text }))
    store.sync(snapshotItem({ status: 'expired' }))
    store.sync(snapshotItem({ status: 'expired' }))
    await vi.waitFor(() => expect(callbacks.restoreText).toHaveBeenCalledOnce())
    store.sync(snapshotItem({ status: 'expired' }))
    expect(callbacks.restoreText).toHaveBeenCalledWith(text)
    expect(api.get).toHaveBeenCalledOnce()
    expect(store.getSnapshot()[0].restore).toEqual({ kind: 'restored' })
  })

  it('reads the text of an ended input wait again after a failed read, and offers it once (2-7)', async () => {
    const text = '이번 주 일정 정리'
    let reads = 0
    const { api, callbacks, store } = setup(async () => {
      reads += 1
      if (reads === 1) throw new ApiError(502, 'bad_gateway', 'Bad gateway')
      return parseConnectionWaitResponse(restWait({ status: 'expired', input_text: text }))
    })
    store.sync(snapshotItem({ status: 'expired' }))
    await vi.waitFor(() => expect(api.get).toHaveBeenCalledOnce())
    await new Promise((resolve) => setTimeout(resolve, 0))
    expect(store.getSnapshot()[0].restore).toBeUndefined()
    expect(callbacks.restoreText).not.toHaveBeenCalled()

    await store.refresh(waitId)
    store.sync(snapshotItem({ status: 'expired' }))
    expect(callbacks.restoreText).toHaveBeenCalledExactlyOnceWith(text)
    expect(store.getSnapshot()[0].restore).toEqual({ kind: 'restored' })
  })

  it('takes whether a check was requested from the server, so another device agrees (2-5, 2-A13)', async () => {
    const other = setup()
    other.store.sync(snapshotItem({ lastOutcome: 'unresolved', checkRequested: true }))
    expect(other.store.getSnapshot()[0].checkRequested).toBe(true)

    const fresh = setup(reply({ last_outcome: 'unresolved', check_requested: true }))
    fresh.store.sync(snapshotItem({ lastOutcome: 'unresolved' }))
    expect(fresh.store.getSnapshot()[0]).toMatchObject({ checkRequested: false, revision: 0 })
    await fresh.store.refresh(waitId)
    expect(fresh.store.getSnapshot()[0]).toMatchObject({ checkRequested: true, revision: 1 })
    fresh.store.sync(snapshotItem({ lastOutcome: 'unresolved' }))
    expect(fresh.store.getSnapshot()[0].checkRequested).toBe(true)
    expect(window.localStorage.length).toBe(0)
  })

  describe('a retry wait the user overtakes with their own retry (2-A20h)', () => {
    const text = '이번 주 일정 정리'
    const retryItem = (status: string, continuation: string | null = null) =>
      snapshotItem({
        targetKind: 'retry',
        status,
        continuation,
        sourceRunId: runId,
        inputId: 'input-failed',
      })

    it('shows no notice and keeps the text away in a tab that did not send the retry', async () => {
      const { api, callbacks, store } = setup(
        reply({ target_kind: 'retry', status: 'superseded', continuation: 'retry_submitted' }),
      )
      store.sync(retryItem('superseded', 'retry_submitted'))
      await vi.waitFor(() => expect(store.getSnapshot()).toHaveLength(1))
      expect(connectionWaitEnding(store.getSnapshot()[0])).toBeNull()
      expect(api.get).not.toHaveBeenCalled()
      expect(callbacks.restoreText).not.toHaveBeenCalled()
    })

    it('reads the queue again when an active retry wait ends this way, without the text', async () => {
      const { api, callbacks, store } = setup(
        reply({ target_kind: 'retry', status: 'superseded', continuation: 'retry_submitted' }),
      )
      store.sync(retryItem('waiting'))
      await store.refresh(waitId)
      expect(store.getSnapshot()[0]).toMatchObject({
        status: 'superseded',
        continuation: 'retry_submitted',
      })
      expect(callbacks.onEnded).toHaveBeenCalledOnce()
      expect(api.get).toHaveBeenCalledOnce()
      expect(callbacks.restoreText).not.toHaveBeenCalled()
    })

    it('still puts the text back when another request overtook the retry wait (2-A22)', async () => {
      const { callbacks, store } = setup(
        reply({ target_kind: 'retry', status: 'superseded', input_text: text }),
      )
      store.sync(retryItem('waiting'))
      store.sync(retryItem('superseded'))
      await vi.waitFor(() => expect(callbacks.restoreText).toHaveBeenCalledExactlyOnceWith(text))
      expect(connectionWaitEnding(store.getSnapshot()[0])).toBe('supersededRetry')
    })
  })

  describe('a wait the queue list shows before the store knows it (2-A13, 2-A28)', () => {
    const waitingRow = (overrides: Record<string, unknown> = {}) =>
      queuedInput({
        id: 'input-other-tab',
        connection_wait: { wait_id: waitId, status: 'waiting' },
        ...overrides,
      })

    it('reads the wait once and tracks it for the queued input', async () => {
      const read = Promise.withResolvers<ConnectionWaitUpdate>()
      const { api, store } = setup(() => read.promise)
      store.observeQueue([waitingRow()])
      store.observeQueue([waitingRow()])
      expect(api.get).toHaveBeenCalledOnce()
      read.resolve(parseConnectionWaitResponse(restWait({ last_outcome: 'unresolved' })))
      await vi.waitFor(() => expect(store.getSnapshot()).toHaveLength(1))
      expect(store.getSnapshot()[0]).toMatchObject({
        waitId,
        targetKind: 'input',
        status: 'waiting',
        inputId: 'input-other-tab',
        seenActive: true,
      })
      store.observeQueue([waitingRow()])
      expect(api.get).toHaveBeenCalledOnce()
    })

    it('keeps tracking the wait when its first read fails, so the next read fills it in', async () => {
      const read = vi
        .fn<() => Promise<ConnectionWaitUpdate>>()
        .mockRejectedValueOnce(new ApiError(503, 'SERVICE_UNAVAILABLE', 'Try again'))
        .mockImplementation(reply({ last_outcome: 'unresolved', check_requested: true }))
      const { api, store } = setup(read)
      store.observeQueue([waitingRow()])
      await new Promise((resolve) => setTimeout(resolve, 0))
      expect(store.getSnapshot()).toMatchObject([
        { waitId, targetKind: 'input', status: 'waiting', inputId: 'input-other-tab' },
      ])

      await store.refresh(waitId)
      expect(api.get).toHaveBeenCalledTimes(2)
      expect(store.getSnapshot()).toMatchObject([
        {
          waitId,
          status: 'waiting',
          lastOutcome: 'unresolved',
          checkRequested: true,
          inputId: 'input-other-tab',
          requirements: [{ resource: { name: 'Confluence' } }],
        },
      ])
    })

    it('leaves rows alone that are not pending, have no active wait, or whose wait is gone', async () => {
      const gone = new ApiError(404, 'TOOL_CONNECTION_WAIT_NOT_FOUND', 'Not found')
      const { api, store } = setup(() => Promise.reject(gone))
      store.observeQueue([
        waitingRow({ status: 'claimed', run_id: runId }),
        waitingRow({ connection_wait: { wait_id: 'wait-ended', status: 'released' } }),
        waitingRow({ connection_wait: null }),
      ])
      expect(api.get).not.toHaveBeenCalled()
      store.observeQueue([waitingRow()])
      expect(api.get).toHaveBeenCalledOnce()
      await new Promise((resolve) => setTimeout(resolve, 0))
      store.observeQueue([waitingRow()])
      expect(api.get).toHaveBeenCalledOnce()
      expect(store.getSnapshot()).toEqual([])
    })
  })

  describe('a conversation that became protected while a wait was open (C03)', () => {
    const hidden = { requirements: [], input_text: null }

    it('drops the tools the wait API no longer shows, on GET, check and cancel', async () => {
      for (const call of ['refresh', 'check', 'cancel'] as const) {
        const { store } = setup(reply(hidden))
        store.announce({
          waitId,
          inputId: 'input-1',
          requirements: [connectionRequirement({}, { kind: 'oauth', credential_id: 'cred-1' })],
        })
        expect(store.getSnapshot()[0].requirements).toHaveLength(1)
        await store[call](waitId)
        expect(store.getSnapshot()[0].requirements).toEqual([])
      }
    })

    it('takes an empty requirement list in a snapshot item as the answer, not a gap', async () => {
      const { store } = setup()
      store.sync(snapshotItem())
      store.sync(snapshotItem({ requirements: [] }))
      expect(store.getSnapshot()[0].requirements).toEqual([])
    })

    it('shows the open tab the same queued wait a reload shows', async () => {
      const protectedSnapshot = parseWireChatSnapshot(envelope, threadId).connectionWaits ?? []
      const row = queuedInput({
        id: 'input-1',
        connection_wait: { wait_id: waitId, status: 'waiting' },
      })
      const visible = (store: ReturnType<typeof setup>['store']) =>
        store
          .getSnapshot()
          .map(({ waitId, targetKind, status, inputId, requirements, inputText }) => ({
            waitId,
            targetKind,
            status,
            inputId,
            requirements,
            inputText,
          }))

      const open = setup(reply(hidden))
      open.store.sync(snapshotItem())
      open.store.sync(protectedSnapshot)
      open.store.observeQueue([row])
      await open.store.refresh(waitId)

      const reloaded = setup(reply(hidden))
      reloaded.store.sync(protectedSnapshot)
      reloaded.store.observeQueue([row])
      await vi.waitFor(() => expect(reloaded.api.get).toHaveBeenCalledOnce())
      await new Promise((resolve) => setTimeout(resolve, 0))

      expect(visible(reloaded.store)).toEqual([
        expect.objectContaining({ waitId, status: 'waiting', requirements: [], inputText: null }),
      ])
      expect(visible(open.store)).toEqual(visible(reloaded.store))
    })

    it('forgets a sent text the server now hides, so an ended wait does not show it', async () => {
      const text = '비공개로 쓴 초안'
      let protectedNow = false
      const { callbacks, store } = setup(async () =>
        parseConnectionWaitResponse(
          restWait({ status: 'canceled', ...(protectedNow ? hidden : { input_text: text }) }),
        ),
      )
      callbacks.restoreText.mockImplementation((value) => ({
        kind: 'textNotRestored',
        text: value,
      }))
      store.sync(snapshotItem())
      await store.refresh(waitId)
      expect(store.getSnapshot()[0].restore).toEqual({ kind: 'textNotRestored', text })

      protectedNow = true
      await store.refresh(waitId)
      expect(JSON.stringify(store.getSnapshot())).not.toContain(text)
      expect(callbacks.restoreText).toHaveBeenCalledOnce()
    })

    it('puts nothing back when a wait ends after its conversation became protected', async () => {
      const { callbacks, store } = setup(reply({ status: 'expired', ...hidden }))
      store.sync(snapshotItem())
      await store.refresh(waitId)
      await new Promise((resolve) => setTimeout(resolve, 0))
      expect(store.getSnapshot()[0]).toMatchObject({ status: 'expired', requirements: [] })
      expect(store.getSnapshot()[0].restore).toBeNull()
      expect(callbacks.restoreText).not.toHaveBeenCalled()
    })

    it('keeps what a queue row or the snapshot cannot know', async () => {
      const { store } = setup(reply({ status: 'canceled', input_text: '이번 주 일정 정리' }))
      store.sync(snapshotItem())
      await store.refresh(waitId)
      store.sync(snapshotItem({ status: 'canceled' }))
      expect(store.getSnapshot()[0]).toMatchObject({
        inputText: '이번 주 일정 정리',
        requirements: [{ resource: { name: 'Confluence' } }],
      })
    })
  })

  it('forgets a wait the server no longer shows and lets the queue read again', async () => {
    const gone = new ApiError(404, 'TOOL_CONNECTION_WAIT_NOT_FOUND', 'Not found')
    const { callbacks, store } = setup(() => Promise.reject(gone))
    store.sync(snapshotItem())
    await store.refresh(waitId)
    expect(store.getSnapshot()).toEqual([])
    expect(callbacks.onGone).toHaveBeenCalledOnce()
  })

  describe('a checkpoint wait released while other answers remain (3-2)', () => {
    const slots = [{ interruptId: 'interrupt-auth', attempt: 1 }]
    const checkpoint = (overrides: Record<string, unknown> = {}) =>
      snapshotItem({ targetKind: 'checkpoint', sourceRunId: runId, inputId: null, ...overrides })
    const released = (continuation: string, extra: Record<string, unknown> = {}) =>
      reply({ target_kind: 'checkpoint', status: 'released', continuation, ...extra })

    it('keeps the slots of the snapshot when the wait API answers without them', async () => {
      const { store } = setup(released('awaiting_other_slots'))
      store.sync(checkpoint({ slots }))
      await store.refresh(waitId)
      expect(store.getSnapshot()[0]).toMatchObject({
        status: 'released',
        continuation: 'awaiting_other_slots',
        slots,
      })
    })

    it('does not call such a release already continuing when it answers a cancel', async () => {
      const waiting = setup(released('awaiting_other_slots'))
      waiting.store.sync(checkpoint({ slots }))
      const remaining = await waiting.store.cancel(waitId)
      expect(remaining?.status).toBe('released')
      expect(remaining?.alreadyContinuing).toBeFalsy()

      const resumed = setup(released('resumed', { continuation_run_id: 'run-resumed' }))
      resumed.store.sync(checkpoint({ slots }))
      expect((await resumed.store.cancel(waitId))?.alreadyContinuing).toBe(true)
    })
  })
})

describe('the slots of a checkpoint wait in the snapshot (3-2)', () => {
  const checkpoint = (slots: unknown) =>
    parseWireChatSnapshot(
      {
        ...envelope,
        connectionWaits: [
          snapshotWait({
            targetKind: 'checkpoint',
            status: 'released',
            continuation: 'awaiting_other_slots',
            sourceRunId: runId,
            inputId: null,
            slots,
          }),
        ],
      },
      threadId,
    ).connectionWaits[0]

  it('reads which interrupt and attempt each slot answers, and drops broken slots', () => {
    expect(
      checkpoint([
        { interruptId: 'interrupt-auth', authRequestId: 'auth-request-1', attempt: 2 },
        { interruptId: '', attempt: 1 },
        { interruptId: 'interrupt-other' },
        { interruptId: 'interrupt-half', attempt: 1.5 },
        'broken',
      ]).slots,
    ).toEqual([{ interruptId: 'interrupt-auth', attempt: 2 }])
    expect(checkpoint(undefined).slots).toEqual([])
    expect(checkpoint('broken').slots).toEqual([])
  })

  it('counts the release for a card only with the same interrupt and attempt', () => {
    const wait = checkpoint([{ interruptId: 'interrupt-auth', attempt: 2 }])
    expect(awaitsOtherSlotsFor(wait, 'interrupt-auth', 2)).toBe(true)
    expect(awaitsOtherSlotsFor(wait, 'interrupt-auth', 1)).toBe(false)
    expect(awaitsOtherSlotsFor(wait, 'interrupt-approval', 2)).toBe(false)
    expect(awaitsOtherSlotsFor(wait, null, 2)).toBe(false)
    expect(awaitsOtherSlotsFor({ ...wait, continuation: 'resumed' }, 'interrupt-auth', 2)).toBe(
      false,
    )
    expect(awaitsOtherSlotsFor({ ...wait, status: 'waiting' }, 'interrupt-auth', 2)).toBe(false)
    expect(awaitsOtherSlotsFor({ ...wait, slots: [] }, 'interrupt-auth', 2)).toBe(false)
  })
})

describe('connection wait copy in every catalog (2-7)', () => {
  const keys = [
    'chat.connection.status.checking',
    'chat.connection.status.connected',
    'chat.connection.status.otherSlots',
    'chat.connection.status.checkFailedOauth',
    'chat.connection.status.checkFailedSetup',
    'chat.connection.status.checkFailedOwner',
    'chat.connection.status.checkUnavailable',
    'chat.connection.status.continueUnavailable',
    'chat.connection.status.alreadyContinuing',
    'chat.connection.status.canceled.title',
    'chat.connection.status.canceled.body',
    'chat.connection.status.textRestored',
    'chat.connection.status.textNotRestored',
    'chat.connection.status.superseded.title',
    'chat.connection.status.supersededInput.title',
    'chat.connection.status.supersededInput.body',
    'chat.connection.status.supersededRetry.title',
    'chat.connection.status.supersededRetry.body',
    'chat.connection.status.expiredInput.title',
    'chat.connection.status.expiredInput.body',
    'chat.connection.status.expiredRun.title',
    'chat.connection.status.expiredRun.body',
    'chat.connection.status.queueWaiting',
    'chat.connection.status.queueBlocked',
    'chat.connection.sentText',
    'chat.connection.action.copyText',
    'chat.connection.action.recheck',
    'chat.connection.action.cancel',
    'chat.connection.action.closeNotice',
    'chat.connection.status.canceling',
    'chat.connection.status.cancelFailed',
  ]
  const lookup = (catalog: unknown, key: string) =>
    key
      .split('.')
      .reduce<unknown>(
        (node, part) =>
          node && typeof node === 'object' ? (node as Record<string, unknown>)[part] : undefined,
        catalog,
      )

  it.each([
    ['ko', ko],
    ['en', en],
  ])('has every key the wait card uses (%s)', (_, catalog) => {
    for (const key of keys) {
      const text = lookup(catalog, key)
      expect(typeof text, key).toBe('string')
      expect(text, key).not.toBe('')
    }
  })

  it('keeps the spec copy of the wait card', () => {
    expect(lookup(ko, 'chat.connection.status.queueWaiting')).toBe('연결 기다리는 중')
    expect(lookup(ko, 'chat.connection.status.queueBlocked')).toBe(
      '앞 요청이 연결을 기다리고 있어요. 그다음 차례로 보낼게요.',
    )
    expect(lookup(ko, 'chat.connection.status.alreadyContinuing')).toBe(
      '이미 이어서 진행하고 있어요.',
    )
    expect(lookup(ko, 'chat.connection.status.textRestored')).toBe(
      '보낸 글은 입력창에 다시 넣어 두었어요.',
    )
  })
})
