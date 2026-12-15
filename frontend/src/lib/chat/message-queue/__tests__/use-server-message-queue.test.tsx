import { act, renderHook, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const mocks = vi.hoisted(() => ({
  accepting: vi.fn(() => false),
  list: vi.fn(),
  edit: vi.fn(),
  remove: vi.fn(),
  reorder: vi.fn(),
  promote: vi.fn(),
  resume: vi.fn(),
}))

vi.mock('@/lib/hooks/use-feature-settings', () => ({ useAgentInboxAccepting: mocks.accepting }))

vi.mock('@/lib/api/conversation-run-inputs', () => ({
  conversationRunInputsApi: mocks,
}))

import type { ConnectionWaitStatus } from '@/lib/chat/connection-wait'
import { useServerMessageQueue, useWatchForQueueArrivals } from '../use-server-message-queue'
import { queuedInput, queueList } from './server-message-queue-test-fixtures'

describe('useServerMessageQueue', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mocks.accepting.mockReturnValue(false)
    mocks.list.mockResolvedValue({ queue_paused: false, items: [] })
  })

  it('ignores a delayed queue read made before the active output policy changed', async () => {
    const old = Promise.withResolvers<ReturnType<typeof queueList>>()
    mocks.list
      .mockReturnValueOnce(old.promise)
      .mockResolvedValueOnce(queueList([queuedInput({ id: 'new' })]))
    const view = renderHook(
      (version: string) =>
        useServerMessageQueue({
          conversationId: 'conversation-1',
          outputPolicyVersion: version,
          submit: vi.fn(),
          onClaimedRun: vi.fn(),
        }),
      { initialProps: 'old-policy' },
    )
    view.rerender('new-policy')
    await waitFor(() => expect(view.result.current.snapshot.items[0]?.id).toBe('new'))
    await act(async () => {
      old.resolve(queueList([queuedInput({ id: 'old' })]))
    })
    expect(view.result.current.snapshot.items.map((row) => row.id)).toEqual(['new'])
    view.unmount()
  })

  it('discovers agent inputs in an empty visible queue only while the installation accepts them', async () => {
    vi.useFakeTimers()
    const hook = renderHook(() => {
      const queue = useServerMessageQueue({
        conversationId: 'inbox',
        submit: vi.fn(),
        onClaimedRun: vi.fn(),
      })
      useWatchForQueueArrivals('inbox', queue.controller, queue.snapshot)
    })
    try {
      await act(() => vi.advanceTimersByTimeAsync(10_000))
      expect(mocks.list).toHaveBeenCalledTimes(1)
      mocks.accepting.mockReturnValue(true)
      hook.rerender()
      await act(() => vi.advanceTimersByTimeAsync(10_000))
      expect(mocks.list).toHaveBeenCalledTimes(2)
      const visible = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden')
      await act(() => vi.advanceTimersByTimeAsync(10_000))
      expect(mocks.list).toHaveBeenCalledTimes(2)
      visible.mockReturnValue('visible')
      await act(async () => {
        document.dispatchEvent(new Event('visibilitychange'))
      })
      expect(mocks.list).toHaveBeenCalledTimes(3)
    } finally {
      hook.unmount()
      vi.restoreAllMocks()
      vi.useRealTimers()
    }
  })

  it('hydrates the authoritative queue on mount and exposes one stable controller', async () => {
    const submit = vi.fn()
    const onClaimedRun = vi.fn()
    const createRequestId = () => 'request-1'
    const { result, rerender } = renderHook(
      (props: {
        submit: typeof submit
        onClaimedRun: typeof onClaimedRun
        createRequestId: typeof createRequestId
      }) =>
        useServerMessageQueue({
          conversationId: 'conversation-1',
          ...props,
        }),
      { initialProps: { submit, onClaimedRun, createRequestId } },
    )

    await waitFor(() => expect(mocks.list).toHaveBeenCalledWith('conversation-1'))
    const controller = result.current.controller
    rerender({
      submit: vi.fn(),
      onClaimedRun: vi.fn(),
      createRequestId: () => 'request-2',
    })

    expect(result.current.controller).toBe(controller)
    expect(mocks.list).toHaveBeenCalledOnce()
    expect(result.current.snapshot).toMatchObject({ queuePaused: false, items: [] })
  })

  it('polls a pending server item until it is claimed, then follows the run once', async () => {
    const pending = {
      id: 'input-1',
      conversation_id: 'conversation-1',
      run_id: null,
      client_request_id: 'request-1',
      source: 'chat',
      status: 'pending',
      priority: 0,
      position: 1,
      revision: 1,
      input_payload: { messages: [{ role: 'user', content: 'queued' }] },
      resource_context: [],
      attachment_ids: [],
      checkpoint_id: null,
      claimed_at: null,
      created_at: '2026-09-06T00:00:00',
      updated_at: '2026-09-06T00:00:00',
    } as const
    mocks.list.mockResolvedValueOnce({ queue_paused: false, items: [pending] }).mockResolvedValue({
      queue_paused: false,
      items: [
        {
          ...pending,
          status: 'claimed',
          run_id: 'run-1',
          revision: 2,
          claimed_at: '2026-09-06T00:00:01Z',
        },
      ],
    })
    const onClaimedRun = vi.fn()
    const submit = vi.fn()
    const createRequestId = () => 'request-1'
    const { unmount } = renderHook(() =>
      useServerMessageQueue({
        conversationId: 'conversation-1',
        submit,
        onClaimedRun,
        createRequestId,
        pollIntervalMs: 10,
      }),
    )

    await waitFor(() => expect(onClaimedRun).toHaveBeenCalledExactlyOnceWith('run-1'))
    unmount()
  })

  it('keeps polling an accepted input when its first reconciliation reload fails', async () => {
    const pending = {
      id: 'input-accepted',
      conversation_id: 'conversation-1',
      run_id: null,
      client_request_id: 'request-accepted',
      source: 'chat',
      status: 'pending' as const,
      priority: 0,
      position: 1,
      revision: 1,
      input_payload: { messages: [{ role: 'user', content: 'accepted' }] },
      resource_context: [],
      attachment_ids: [],
      checkpoint_id: null,
      claimed_at: null,
      created_at: '2026-09-06T00:00:00',
      updated_at: '2026-09-06T00:00:00',
    } as const
    mocks.list
      .mockResolvedValueOnce({ queue_paused: false, items: [] })
      .mockRejectedValueOnce(new Error('reload unavailable'))
      .mockResolvedValue({
        queue_paused: false,
        items: [{ ...pending, status: 'claimed', run_id: 'run-accepted', revision: 2 }],
      })
    const submit = vi.fn().mockResolvedValue({
      inputId: pending.id,
      inputStatus: 'pending',
      revision: 1,
      position: 1,
    })
    const onClaimedRun = vi.fn()
    const createRequestId = () => 'request-accepted'
    const { result, unmount } = renderHook(() =>
      useServerMessageQueue({
        conversationId: 'conversation-1',
        submit,
        onClaimedRun,
        createRequestId,
        pollIntervalMs: 10,
      }),
    )

    await waitFor(() => expect(mocks.list).toHaveBeenCalledTimes(1))
    await act(async () => {
      await result.current.controller.enqueue({
        role: 'user',
        content: [{ type: 'text', text: 'accepted' }],
        attachments: [],
        createdAt: new Date('2026-09-06T00:00:00Z'),
        parentId: null,
        sourceId: null,
        runConfig: {},
        metadata: { custom: {} },
      })
    })

    await waitFor(() => expect(onClaimedRun).toHaveBeenCalledExactlyOnceWith('run-accepted'))
    expect(submit).toHaveBeenCalledOnce()
    expect(result.current.snapshot.lastOperation).toMatchObject({
      kind: 'applied',
      inputId: 'input-accepted',
      runId: 'run-accepted',
    })
    unmount()
  })

  it('does not poll every second for inputs held behind an active retry wait, and polls again once it ends', async () => {
    vi.useFakeTimers()
    mocks.list.mockResolvedValue(
      queueList([
        queuedInput({ id: 'input-failed', status: 'failed', run_id: 'run-failed', position: 1 }),
        queuedInput({ id: 'input-behind', position: 2 }),
      ]),
    )
    const hook = renderHook(
      (status: ConnectionWaitStatus) =>
        useServerMessageQueue({
          conversationId: 'conversation-1',
          submit: vi.fn(),
          onClaimedRun: vi.fn(),
          connectionWaits: [
            { waitId: 'wait-retry', targetKind: 'retry', inputId: 'input-failed', status },
          ],
        }),
      { initialProps: 'waiting' as ConnectionWaitStatus },
    )
    try {
      await act(() => vi.advanceTimersByTimeAsync(10_000))
      expect(mocks.list).toHaveBeenCalledTimes(1)
      hook.rerender('superseded')
      await act(() => vi.advanceTimersByTimeAsync(3_000))
      expect(mocks.list).toHaveBeenCalledTimes(4)
    } finally {
      hook.unmount()
      vi.useRealTimers()
    }
  })

  it('reads only the card while a connection wait holds the queue, and attaches the run once after one refresh on release (2-A28)', async () => {
    vi.useFakeTimers()
    mocks.accepting.mockReturnValue(true)
    const waiting = queuedInput({ connection_wait: { wait_id: 'wait-1', status: 'waiting' } })
    const behind = queuedInput({ id: 'input-behind', position: 2 })
    let serverReleased = false
    mocks.list.mockImplementation(async () =>
      serverReleased
        ? queueList([
            {
              ...waiting,
              status: 'claimed',
              run_id: 'run-1',
              claimed_at: '2026-09-06T00:00:01Z',
              connection_wait: null,
            },
            behind,
          ])
        : queueList([waiting, behind]),
    )
    const onClaimedRun = vi.fn()
    const hook = renderHook(
      (status: ConnectionWaitStatus) => {
        const connectionWaits = [
          { waitId: 'wait-1', targetKind: 'input' as const, inputId: waiting.id, status },
        ]
        const queue = useServerMessageQueue({
          conversationId: 'conversation-1',
          submit: vi.fn(),
          onClaimedRun,
          connectionWaits,
        })
        useWatchForQueueArrivals(
          'conversation-1',
          queue.controller,
          queue.snapshot,
          connectionWaits,
        )
        return queue
      },
      { initialProps: 'waiting' as ConnectionWaitStatus },
    )
    try {
      await act(() => vi.advanceTimersByTimeAsync(600_000))
      expect(mocks.list).toHaveBeenCalledTimes(1)
      serverReleased = true
      hook.rerender('released')
      await act(async () => {
        await hook.result.current.controller.refresh()
      })
      expect(onClaimedRun).toHaveBeenCalledExactlyOnceWith('run-1')
      expect(mocks.list).toHaveBeenCalledTimes(2)
    } finally {
      hook.unmount()
      vi.useRealTimers()
    }
  })

  it('does not watch for arrivals while an active retry wait holds the queue, and watches again once it ends', async () => {
    vi.useFakeTimers()
    mocks.accepting.mockReturnValue(true)
    mocks.list.mockResolvedValue(
      queueList([
        queuedInput({ id: 'input-failed', status: 'failed', run_id: 'run-failed', position: 1 }),
      ]),
    )
    const hook = renderHook(
      (status: ConnectionWaitStatus) => {
        const connectionWaits = [
          { waitId: 'wait-retry', targetKind: 'retry' as const, inputId: 'input-failed', status },
        ]
        const queue = useServerMessageQueue({
          conversationId: 'conversation-1',
          submit: vi.fn(),
          onClaimedRun: vi.fn(),
          connectionWaits,
        })
        useWatchForQueueArrivals(
          'conversation-1',
          queue.controller,
          queue.snapshot,
          connectionWaits,
        )
      },
      { initialProps: 'waiting' as ConnectionWaitStatus },
    )
    try {
      await act(() => vi.advanceTimersByTimeAsync(600_000))
      expect(mocks.list).toHaveBeenCalledTimes(1)
      hook.rerender('canceled')
      await act(() => vi.advanceTimersByTimeAsync(10_000))
      expect(mocks.list).toHaveBeenCalledTimes(2)
    } finally {
      hook.unmount()
      vi.useRealTimers()
    }
  })

  it('polls for the claim once the tracked wait ended, even while the queue list still shows it waiting', async () => {
    vi.useFakeTimers()
    const waiting = queuedInput({ connection_wait: { wait_id: 'wait-1', status: 'waiting' } })
    mocks.list.mockResolvedValueOnce(queueList([waiting])).mockResolvedValue(
      queueList([
        {
          ...waiting,
          status: 'claimed',
          run_id: 'run-1',
          claimed_at: '2026-09-06T00:00:01Z',
          connection_wait: null,
        },
      ]),
    )
    const onClaimedRun = vi.fn()
    const hook = renderHook(
      (status: ConnectionWaitStatus) =>
        useServerMessageQueue({
          conversationId: 'conversation-1',
          submit: vi.fn(),
          onClaimedRun,
          connectionWaits: [{ waitId: 'wait-1', targetKind: 'input', inputId: waiting.id, status }],
        }),
      { initialProps: 'waiting' as ConnectionWaitStatus },
    )
    try {
      await act(() => vi.advanceTimersByTimeAsync(10_000))
      expect(mocks.list).toHaveBeenCalledTimes(1)
      hook.rerender('released')
      await act(() => vi.advanceTimersByTimeAsync(1_000))
      expect(onClaimedRun).toHaveBeenCalledExactlyOnceWith('run-1')
    } finally {
      hook.unmount()
      vi.useRealTimers()
    }
  })
})
