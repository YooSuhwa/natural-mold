import { act, renderHook, waitFor } from '@testing-library/react'
import { useSyncExternalStore } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { ApiError } from '@/lib/api/errors'
import { wireRequirement } from '@/lib/chat/__tests__/connection-requirement-fixtures'
import {
  connectionWaitEnding,
  connectionWaitListSchema,
  parseConnectionWaitResponse,
} from '@/lib/chat/connection-wait'
import {
  createConnectionWaitStore,
  type ConnectionWaitCallbacks,
} from '@/lib/chat/connection-wait-store'
import {
  message,
  queuedInput,
  queueList,
} from '@/lib/chat/message-queue/__tests__/server-message-queue-test-fixtures'

import { useAgUiChatActions } from '../chat-actions'

const mocks = vi.hoisted(() => ({ list: vi.fn(), cancel: vi.fn() }))
vi.mock('@/lib/api/conversation-run-inputs', () => ({
  conversationRunInputsApi: { list: mocks.list },
}))
vi.mock('@/lib/hooks/use-conversation-runs', () => ({
  useCancelConversationRun: () => ({ mutateAsync: mocks.cancel }),
}))

const agent = { readSnapshot: vi.fn(), submitQueuedInput: vi.fn(), retryFailedInput: vi.fn() }
const options = {
  agent,
  conversationId: 'conversation-1',
  activeRunId: null as string | null,
  activePhysicalRunId: null as string | null,
  onClaimedRun: vi.fn(),
}

describe('failed-input retry refused for a connection', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    mocks.list.mockResolvedValue(queueList([]))
  })

  it('does not reconcile and gives the next retry a new request id', async () => {
    const input = queuedInput({ status: 'failed', run_id: 'failed-run' })
    const refusal = new ApiError(409, 'credential_binding_required', 'Connect first', {
      connection: { requirements: [wireRequirement()] },
    })
    agent.retryFailedInput.mockRejectedValueOnce(refusal).mockRejectedValueOnce(refusal)
    const { result } = renderHook(() => useAgUiChatActions(options))

    await act(async () => {
      await expect(result.current.retryFailedInput(input)).rejects.toBe(refusal)
    })
    await act(async () => {
      await expect(result.current.retryFailedInput(input)).rejects.toBe(refusal)
    })
    const [first, second] = agent.retryFailedInput.mock.calls.map(([, requestId]) => requestId)
    expect(first).not.toBe(second)
    expect(agent.readSnapshot).not.toHaveBeenCalled()
  })
})

describe('connection waits around a send the chat makes itself', () => {
  const sentText = '이번 주 일정 정리'
  const wait = (overrides: Record<string, unknown>) =>
    connectionWaitListSchema.parse([
      {
        waitId: 'wait-1',
        targetKind: 'input',
        status: 'waiting',
        continuation: null,
        lastOutcome: null,
        sourceRunId: null,
        inputId: 'input-1',
        continuationRunId: null,
        requirements: [wireRequirement()],
        ...overrides,
      },
    ])
  function waitStore(inputText: string | null = sentText) {
    const callbacks = {
      onEnded: vi.fn<ConnectionWaitCallbacks['onEnded']>(),
      onGone: vi.fn<ConnectionWaitCallbacks['onGone']>(),
      restoreText: vi.fn<ConnectionWaitCallbacks['restoreText']>(() => ({ kind: 'restored' })),
    }
    const api = { get: vi.fn(), check: vi.fn(), cancel: vi.fn() }
    api.get.mockImplementation(async () => {
      const [current] = store.getSnapshot()
      return parseConnectionWaitResponse({
        wait_id: current.waitId,
        target_kind: current.targetKind,
        status: current.status,
        continuation: null,
        last_outcome: null,
        continuation_run_id: null,
        requirements: [wireRequirement()],
        expires_at: '2026-12-13T09:00:00Z',
        input_text: inputText,
      })
    })
    const store = createConnectionWaitStore('conversation-1', () => callbacks, api)
    return { store, callbacks, api }
  }

  beforeEach(() => {
    vi.resetAllMocks()
    window.localStorage.clear()
    mocks.list.mockResolvedValue(queueList([]))
  })

  it('closes the ended wait notice once the queued send is accepted, so a reload does not put the text back', async () => {
    const { store, callbacks } = waitStore()
    store.sync(wait({ status: 'canceled' }))
    await waitFor(() => expect(callbacks.restoreText).toHaveBeenCalledExactlyOnceWith(sentText))
    agent.submitQueuedInput.mockResolvedValue({
      inputId: 'input-2',
      inputStatus: 'pending',
      revision: 1,
      position: 1,
    })
    const { result } = renderHook(() =>
      useAgUiChatActions({ ...options, connectionWaitStore: store }),
    )
    await act(() => result.current.actions.queueDraft(message(sentText), false))
    expect(store.getSnapshot()[0].dismissed).toBe(true)

    const reloaded = waitStore()
    reloaded.store.sync(wait({ status: 'canceled' }))
    await act(async () => {})
    expect(reloaded.store.getSnapshot()[0].dismissed).toBe(true)
    expect(reloaded.callbacks.restoreText).not.toHaveBeenCalled()
  })

  it('closes the notice of a retry wait the server ended once the user’s own retry is accepted, so a reload does not put the text back', async () => {
    const ended = () =>
      wait({
        targetKind: 'retry',
        status: 'superseded',
        sourceRunId: 'failed-run',
        inputId: 'input-failed',
      })
    const { store, callbacks } = waitStore()
    store.sync(ended())
    await waitFor(() => expect(callbacks.restoreText).toHaveBeenCalledExactlyOnceWith(sentText))
    agent.retryFailedInput.mockResolvedValue({
      inputId: 'input-retry',
      inputStatus: 'pending',
      revision: 1,
      position: 1,
    })
    const { result } = renderHook(() =>
      useAgUiChatActions({ ...options, connectionWaitStore: store }),
    )
    await act(() =>
      result.current.retryFailedInput(
        queuedInput({ id: 'input-failed', status: 'failed', run_id: 'failed-run' }),
      ),
    )
    expect(agent.retryFailedInput).toHaveBeenCalledOnce()
    expect(store.getSnapshot()[0].dismissed).toBe(true)

    const reloaded = waitStore()
    reloaded.store.sync(ended())
    await act(async () => {})
    expect(reloaded.store.getSnapshot()[0].dismissed).toBe(true)
    expect(reloaded.callbacks.restoreText).not.toHaveBeenCalled()
  })
})

describe('a retry wait the user’s own retry ends (2-A20h)', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    vi.useFakeTimers()
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  it('reads the wait as soon as the retry is accepted, so the retry is not held behind it and nothing is put back', async () => {
    const callbacks = {
      onEnded: vi.fn<ConnectionWaitCallbacks['onEnded']>(),
      onGone: vi.fn<ConnectionWaitCallbacks['onGone']>(),
      restoreText: vi.fn<ConnectionWaitCallbacks['restoreText']>(() => ({ kind: 'restored' })),
    }
    const api = {
      get: vi.fn(async () =>
        parseConnectionWaitResponse({
          wait_id: 'wait-retry',
          target_kind: 'retry',
          status: 'superseded',
          continuation: 'retry_submitted',
          last_outcome: null,
          continuation_run_id: null,
          requirements: [wireRequirement()],
          expires_at: '2026-12-13T09:00:00Z',
          input_text: null,
        }),
      ),
      check: vi.fn(),
      cancel: vi.fn(),
    }
    const store = createConnectionWaitStore('conversation-1', () => callbacks, api)
    store.sync(
      connectionWaitListSchema.parse([
        {
          waitId: 'wait-retry',
          targetKind: 'retry',
          status: 'waiting',
          continuation: null,
          lastOutcome: null,
          sourceRunId: 'failed-run',
          inputId: 'input-failed',
          continuationRunId: null,
          requirements: [wireRequirement()],
        },
      ]),
    )
    const failed = queuedInput({
      id: 'input-failed',
      status: 'failed',
      run_id: 'failed-run',
      position: 3,
      created_at: '2026-12-12T09:00:00',
    })
    const retry = queuedInput({
      id: 'input-retry',
      client_request_id: 'agui-retry:input-failed',
      position: 3,
      created_at: '2026-12-12T09:01:00',
    })
    mocks.list.mockResolvedValue(queueList([failed]))
    agent.retryFailedInput.mockImplementation(async () => {
      mocks.list.mockResolvedValueOnce(queueList([failed, retry])).mockResolvedValue(
        queueList([
          failed,
          {
            ...retry,
            status: 'claimed',
            run_id: 'run-retry',
            claimed_at: '2026-12-12T09:01:01Z',
          },
        ]),
      )
      return { inputId: retry.id, inputStatus: 'pending', revision: 1, position: 3 }
    })
    const { result } = renderHook(() => {
      const waits = useSyncExternalStore(store.subscribe, store.getSnapshot, store.getSnapshot)
      return useAgUiChatActions({ ...options, connectionWaits: waits, connectionWaitStore: store })
    })
    await act(() => vi.advanceTimersByTimeAsync(0))

    await act(() => result.current.retryFailedInput(failed))
    await act(() => vi.advanceTimersByTimeAsync(1_000))
    expect(options.onClaimedRun).toHaveBeenCalledExactlyOnceWith('run-retry')
    const [ended] = store.getSnapshot()
    expect(ended).toMatchObject({ status: 'superseded', continuation: 'retry_submitted' })
    expect(connectionWaitEnding(ended)).toBeNull()
    expect(callbacks.onEnded).toHaveBeenCalledOnce()
    expect(callbacks.restoreText).not.toHaveBeenCalled()
    expect(api.get).toHaveBeenCalledOnce()
  })
})

describe('a queued send the server accepted, whose input ended before the queue was read (2-7)', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    vi.useFakeTimers()
    mocks.list.mockResolvedValue(queueList([]))
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  it.each([
    { path: 'answered', status: 'failed' },
    { path: 'answered', status: 'canceled' },
    { path: 'reconciled', status: 'failed' },
    { path: 'reconciled', status: 'canceled' },
  ] as const)(
    'confirms the send and stops polling for a claim ($path send, input listed $status)',
    async ({ path, status }) => {
      const runId = status === 'failed' ? 'run-failed' : null
      agent.submitQueuedInput.mockImplementation(async (draft: { readonly id: string }) => {
        mocks.list.mockResolvedValue(
          queueList([
            queuedInput({
              id: 'input-ended',
              client_request_id: draft.id,
              status,
              run_id: runId,
              claimed_at: runId && '2026-12-12T09:10:00Z',
            }),
          ]),
        )
        if (path === 'answered') {
          return { inputId: 'input-ended', inputStatus: 'pending', revision: 1, position: 1 }
        }
        agent.readSnapshot.mockResolvedValue({ runId: draft.id, inputId: 'input-ended' })
        throw new TypeError('response lost')
      })
      const { result } = renderHook(() => useAgUiChatActions(options))
      await act(() => vi.advanceTimersByTimeAsync(0))

      await act(() => result.current.actions.queueDraft(message('이번 주 일정 정리'), false))
      const reads = mocks.list.mock.calls.length
      await act(() => vi.advanceTimersByTimeAsync(10_000))
      expect(mocks.list).toHaveBeenCalledTimes(reads)
      expect(agent.submitQueuedInput).toHaveBeenCalledOnce()
      expect(result.current.messageQueue.getSnapshot()).toMatchObject({
        lastOperation: { kind: 'settled', inputId: 'input-ended' },
        rejectedSubmission: null,
      })
      expect(result.current.actions.shouldQueue).toBe(false)
      if (runId) expect(options.onClaimedRun).toHaveBeenCalledExactlyOnceWith(runId)
      else expect(options.onClaimedRun).not.toHaveBeenCalled()
    },
  )
})
