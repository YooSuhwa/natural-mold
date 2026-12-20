import { act, renderHook, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import {
  message,
  queuedInput,
  queueList,
} from '@/lib/chat/message-queue/__tests__/server-message-queue-test-fixtures'
import { ApiError } from '@/lib/api/errors'
import { useAgUiChatActions } from '../chat-actions'

const mocks = vi.hoisted(() => ({
  list: vi.fn(),
  cancel: vi.fn(),
}))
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
const file = 'b9230676-eb20-42df-8783-b660570fc34a'
const resource = { kind: 'file', id: file } as const

describe('AG-UI chat actions', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    mocks.list.mockResolvedValue(queueList([]))
  })

  it('retains a queue receipt only for the same conversation and agent during history refresh', () => {
    const initialProps: typeof options & { outputPolicyVersion?: string } = options
    const { result, rerender } = renderHook((value) => useAgUiChatActions(value), { initialProps })
    const initial = result.current.actions.queueDraftState
    rerender({ ...options, outputPolicyVersion: 'known' })
    expect(result.current.actions.queueDraftState).toBe(initial)
    rerender({ ...options, conversationId: 'elsewhere' })
    const elsewhere = result.current.actions.queueDraftState
    expect(elsewhere).not.toBe(initial)
    rerender({ ...options, conversationId: 'elsewhere', agent: { ...agent } })
    expect(result.current.actions.queueDraftState).not.toBe(elsewhere)
  })

  it('rejects queued inputs and branch commands for a dedicated chat before sending a request', async () => {
    const { result } = renderHook(() =>
      useAgUiChatActions({ ...options, conversationCommandsEnabled: false }),
    )
    await expect(result.current.actions.queueDraft(message('draft'), false)).rejects.toThrow()
    await expect(
      result.current.actions.getBranchRunConfig('regenerate', {
        id: 'message',
        metadata: { custom: {} },
      }),
    ).rejects.toThrow()
    expect(agent.readSnapshot).not.toHaveBeenCalled()
    expect(agent.submitQueuedInput).not.toHaveBeenCalled()
  })

  it('enqueues the current user text, stored attachment and selected resources with one durable identity', async () => {
    const item = queuedInput()
    mocks.list.mockResolvedValue(queueList([item]))
    agent.submitQueuedInput.mockResolvedValue({
      inputId: item.id,
      inputStatus: 'pending',
      revision: 1,
      position: 1,
    })
    const { result } = renderHook(() => useAgUiChatActions(options))
    await waitFor(() => expect(result.current.actions.shouldQueue).toBe(true))
    const draft = {
      ...message('queued', [file]),
      runConfig: { custom: { resource_context: [resource] } },
    }
    await act(() => result.current.actions.queueDraft(draft, false))
    const [payload, strategy, requestId] = agent.submitQueuedInput.mock.calls[0]
    expect(payload).toEqual({
      id: requestId,
      text: 'queued',
      attachmentIds: [file],
      resourceContext: { resources: [resource] },
    })
    expect(strategy).toBe('enqueue')
    expect(agent.submitQueuedInput).toHaveBeenCalledTimes(1)
    expect(mocks.cancel).not.toHaveBeenCalled()
  })

  it('blocks another submission while its durable receipt is being reconciled', async () => {
    agent.readSnapshot.mockRejectedValue(new Error('offline'))
    agent.submitQueuedInput.mockRejectedValue(new TypeError('receipt lost'))
    mocks.list.mockRejectedValue(new Error('read offline'))
    const { result } = renderHook(() => useAgUiChatActions(options))
    const draft = message('do this once')
    let accepted!: Promise<void>
    await act(async () => {
      accepted = result.current.actions.queueDraft(draft, true)
    })
    expect(result.current.messageQueue.getSnapshot().rejectedSubmission?.message).toBe(draft)
    await expect(result.current.actions.queueDraft(draft, true)).rejects.toThrow()
    const requestId = agent.submitQueuedInput.mock.calls[0][2]
    agent.readSnapshot.mockResolvedValue({ runId: requestId, inputId: 'stored-input' })
    mocks.list.mockResolvedValue(
      queueList([queuedInput({ id: 'stored-input', client_request_id: 'internal-db-key' })]),
    )
    await act(() => result.current.messageQueue.refresh())
    await accepted
    expect(agent.submitQueuedInput).toHaveBeenCalledTimes(1)
    expect(agent.submitQueuedInput.mock.calls[0][1]).toBe('interrupt')
    expect(mocks.cancel).not.toHaveBeenCalled()
  })

  it('preserves the same command ID on an explicit retry of an unchanged rejected draft', async () => {
    const { result } = renderHook(() =>
      useAgUiChatActions({ ...options, outputPolicyVersion: 'protected-policy' }),
    )
    const draft = message('keep my draft')
    agent.readSnapshot.mockRejectedValueOnce(new ApiError(404, 'NOT_FOUND', 'not found'))
    agent.submitQueuedInput.mockRejectedValueOnce(new TypeError('receipt lost'))
    await act(async () => {
      await expect(result.current.actions.queueDraft(draft, false)).rejects.toThrow()
    })
    agent.submitQueuedInput.mockResolvedValueOnce({
      inputId: 'accepted',
      inputStatus: 'pending',
      revision: 1,
      position: 1,
    })
    await act(() => result.current.actions.queueDraft(draft, false))
    const firstId: string = agent.submitQueuedInput.mock.calls[0][2]
    expect(firstId).toMatch(/^moldy-[bcdfghjklmnpqrtv]{32}$/)
    expect(agent.submitQueuedInput.mock.calls[1][0].id).toBe(firstId)
    expect(agent.submitQueuedInput.mock.calls[1][2]).toBe(firstId)
  })

  it.each(['edit', 'regenerate'] as const)(
    'loads the selected message parent and active head for %s',
    async (operation) => {
      const { result } = renderHook(() => useAgUiChatActions(options))
      agent.readSnapshot.mockResolvedValue({
        messageLinks: [
          { messageId: 'wire', uiMessageId: file, parentCheckpointId: 'parent-checkpoint' },
        ],
        checkpointId: 'current-leaf',
      })
      const selected = {
        id: 'local-id',
        metadata: {
          custom: {
            agui: { messageId: 'wire' },
            moldySelectedCheckpointId: 'current-leaf',
            parentCheckpointId: 'parent-checkpoint',
          },
        },
      }
      const config = await act(() =>
        result.current.actions.getBranchRunConfig(operation, selected, {
          custom: { resource_context: [resource] },
        }),
      )
      expect(config.custom).toEqual({
        resource_context: [resource],
        moldy: { operation, checkpointId: 'parent-checkpoint', expectedHead: 'current-leaf' },
      })
      await expect(
        result.current.actions.getBranchRunConfig(operation, {
          ...selected,
          metadata: {
            custom: { ...selected.metadata.custom, moldySelectedCheckpointId: 'old-leaf' },
          },
        }),
      ).rejects.toThrow()
      await expect(
        result.current.actions.getBranchRunConfig(operation, {
          ...selected,
          metadata: { custom: { ...selected.metadata.custom, parentCheckpointId: 'other-parent' } },
        }),
      ).rejects.toThrow()
      await expect(
        result.current.actions.getBranchRunConfig(operation, {
          id: file,
          metadata: { custom: { agui: { messageId: 'different-branch' } } },
        }),
      ).rejects.toThrow()
      expect(agent.submitQueuedInput).not.toHaveBeenCalled()
    },
  )

  it('cancels only the explicitly displayed physical run and deduplicates a double click', async () => {
    let complete!: () => void
    mocks.cancel.mockReturnValue(
      new Promise<void>((resolve) => {
        complete = resolve
      }),
    )
    const { result, unmount } = renderHook(() =>
      useAgUiChatActions({ ...options, activeRunId: 'public', activePhysicalRunId: 'physical' }),
    )
    expect(mocks.cancel).not.toHaveBeenCalled()
    const first = result.current.actions.stopActiveRun()
    const second = result.current.actions.stopActiveRun()
    expect(mocks.cancel).toHaveBeenCalledExactlyOnceWith('physical')
    complete()
    await act(() => Promise.all([first, second]).then(() => undefined))
    unmount()
    expect(mocks.cancel).toHaveBeenCalledTimes(1)
  })

  it('does not stop a successor or a run in a switched conversation while awaiting GET', async () => {
    const { result, rerender } = renderHook((props) => useAgUiChatActions(props), {
      initialProps: { ...options, activeRunId: 'public' },
    })
    agent.readSnapshot.mockResolvedValueOnce({
      activeRunId: 'successor',
      physicalRunId: 'runs-later',
    })
    await act(() => result.current.actions.stopActiveRun())
    let resolve!: (value: unknown) => void
    agent.readSnapshot.mockReturnValueOnce(
      new Promise((done) => {
        resolve = done
      }),
    )
    const pending = result.current.actions.stopActiveRun()
    rerender({ ...options, conversationId: 'conversation-2', activeRunId: 'next' })
    await act(async () => {
      resolve({ activeRunId: 'public', physicalRunId: 'old-physical' })
      await pending
    })
    expect(mocks.cancel).not.toHaveBeenCalled()
  })

  it('reuses an uncertain failed-input retry ID and follows its claimed row just once', async () => {
    const input = queuedInput({ status: 'failed', run_id: 'failed-run' })
    const { result } = renderHook(() => useAgUiChatActions(options))
    agent.retryFailedInput.mockRejectedValueOnce(new TypeError('response lost'))
    agent.readSnapshot.mockRejectedValueOnce(new Error('reconciliation offline'))
    await act(async () => {
      await expect(result.current.retryFailedInput(input)).rejects.toThrow()
    })
    const request = agent.retryFailedInput.mock.calls[0][1]
    const claimed = queuedInput({
      run_id: 'retry-run',
      status: 'claimed',
      client_request_id: request,
      claimed_at: '2026-11-26T01:00:00Z',
    })
    agent.retryFailedInput.mockResolvedValueOnce({
      inputId: claimed.id,
      inputStatus: 'claimed',
      runId: 'retry-run',
      position: 1,
      revision: 1,
    })
    mocks.list.mockResolvedValue(queueList([claimed]))
    await act(() => result.current.retryFailedInput(input))
    expect(agent.retryFailedInput.mock.calls).toEqual([
      [input.id, request],
      [input.id, request],
    ])
    expect(options.onClaimedRun).toHaveBeenCalledExactlyOnceWith('retry-run')
  })

  it('retries a rejected protected input by its stored ID with the same public command', async () => {
    const input = queuedInput({ status: 'failed', run_id: 'failed-run' })
    const { result } = renderHook(() =>
      useAgUiChatActions({ ...options, outputPolicyVersion: 'protected-policy' }),
    )
    const rejected = new ApiError(503, 'CONVERSATION_GATE_DETECTOR_UNAVAILABLE', 'unavailable')
    agent.retryFailedInput.mockRejectedValueOnce(rejected)
    await act(async () => {
      await expect(result.current.retryFailedInput(input)).rejects.toBe(rejected)
    })
    expect(agent.readSnapshot).not.toHaveBeenCalled()
    const requestId = agent.retryFailedInput.mock.calls[0][1]
    expect(requestId).toMatch(/^moldy-[bcdfghjklmnpqrtv]{32}$/)
    agent.retryFailedInput.mockResolvedValueOnce({ inputId: 'new-input', runId: 'new-run' })
    await act(() =>
      Promise.all([result.current.retryFailedInput(input), result.current.retryFailedInput(input)]),
    )
    expect(agent.retryFailedInput.mock.calls).toEqual([
      [input.id, requestId],
      [input.id, requestId],
    ])
    expect(options.onClaimedRun).toHaveBeenCalledExactlyOnceWith('new-run')
  })

  it('keeps a pending retry receipt across a failed refresh and follows only its claimed row', async () => {
    const input = queuedInput({ status: 'failed', run_id: 'failed-run' })
    const { result } = renderHook(() => useAgUiChatActions(options))
    await waitFor(() => expect(mocks.list).toHaveBeenCalledTimes(1))
    mocks.list.mockRejectedValueOnce(new TypeError('temporarily offline'))
    agent.retryFailedInput.mockResolvedValueOnce({
      inputId: 'stored-retry',
      inputStatus: 'pending',
    })
    await act(() => result.current.retryFailedInput(input))
    const requestId = agent.retryFailedInput.mock.calls[0][1]
    expect(result.current.messageQueue.getSnapshot().lastOperation).toEqual({
      kind: 'queued',
      requestId,
      inputId: 'stored-retry',
    })

    const claim = { status: 'claimed', claimed_at: '2026-11-26T01:00:00Z' } as const
    mocks.list.mockResolvedValueOnce(
      queueList([
        queuedInput({ ...claim, id: 'other-input', run_id: 'other-run' }),
        queuedInput({ ...claim, id: 'stored-retry', run_id: 'retry-run' }),
      ]),
    )
    await act(() => result.current.messageQueue.refresh())
    expect(options.onClaimedRun).toHaveBeenCalledExactlyOnceWith('retry-run')
    expect(agent.retryFailedInput).toHaveBeenCalledTimes(1)
  })
})
