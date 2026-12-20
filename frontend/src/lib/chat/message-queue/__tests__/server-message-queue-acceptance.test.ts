import type { AppendMessage } from '@assistant-ui/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '@/lib/api/errors'
import { waitForChatQueueReceipt } from '@/lib/ag-ui/chat-queue-receipt'

import {
  createServerMessageQueue,
  type QueueRunStartAcceptance,
  type ServerMessageQueueApi,
} from '../server-message-queue'
import { message, queuedInput, queueList } from './server-message-queue-test-fixtures'

describe('createServerMessageQueue acceptance', () => {
  const submit =
    vi.fn<
      (
        message: AppendMessage,
        options: { strategy: 'enqueue' | 'interrupt'; requestId: string },
      ) => Promise<QueueRunStartAcceptance>
    >()
  const api: ServerMessageQueueApi = {
    list: vi.fn(),
    edit: vi.fn(),
    remove: vi.fn(),
    reorder: vi.fn(),
    promote: vi.fn(),
    resume: vi.fn(),
  }
  const onClaimedRun = vi.fn()
  let requestNumber = 0

  beforeEach(() => {
    vi.clearAllMocks()
    requestNumber = 0
  })

  it('persists a normal busy send once and exposes only accepted server queue state', async () => {
    const pending = queuedInput()
    submit.mockResolvedValue({
      inputId: pending.id,
      inputStatus: 'pending',
      revision: 1,
      position: 1,
    })
    vi.mocked(api.list).mockResolvedValue(queueList([pending]))
    const queue = createServerMessageQueue({
      conversationId: 'conversation-1',
      api,
      submit,
      createRequestId: () => `request-${++requestNumber}`,
      onClaimedRun,
    })

    await queue.enqueue(message('queued', ['attachment-1']))

    expect(submit).toHaveBeenCalledOnce()
    expect(submit).toHaveBeenCalledWith(
      expect.objectContaining({ attachments: expect.any(Array) }),
      { strategy: 'enqueue', requestId: 'request-1' },
    )
    expect(queue.adapter.items).toEqual([
      expect.objectContaining({ id: 'input-1', prompt: 'queued' }),
    ])
    expect(queue.getSnapshot().lastOperation).toMatchObject({ kind: 'queued', inputId: 'input-1' })
  })

  it('keeps only the gate refusal code after a rejected busy send', async () => {
    const code = 'CONVERSATION_GATE_POLICY_BLOCKED'
    submit.mockRejectedValue(new ApiError(422, code, 'sensitive-marker'))
    const queue = createServerMessageQueue({
      conversationId: 'conversation-1',
      api,
      submit,
      createRequestId: () => 'request-1',
      onClaimedRun,
    })
    await queue.enqueue(message('sensitive-marker'))
    await expect(
      waitForChatQueueReceipt(queue, 'request-1', new AbortController().signal),
    ).rejects.toMatchObject({ code })
    expect(queue.getSnapshot()).toMatchObject({
      lastOperation: { kind: 'failed', message: code },
      rejectedSubmission: null,
    })
    expect(JSON.stringify(queue.getSnapshot())).not.toContain('sensitive-marker')
    expect(api.list).not.toHaveBeenCalled()
  })

  it.each([
    [409, 'MOLDY_CONTEXT_CHANGED'],
    [404, 'NOT_FOUND'],
    [422, 'CONVERSATION_GATE_POLICY_BLOCKED'],
  ] as const)('cannot restore an invalidated selection after %s', async (status, code) => {
    const id = '8655496d-2734-455c-bd77-a2383cb2e2aa'
    const display = '@SampleAgent'
    submit.mockRejectedValue(new ApiError(status, code, 'refused'))
    vi.mocked(api.list).mockResolvedValue(queueList([]))
    const queue = createServerMessageQueue({
      conversationId: 'conversation-1',
      api,
      submit,
      createRequestId: () => 'request-stale',
      onClaimedRun,
      resolveRequestInputId: async () => null,
    })
    await queue.enqueue({
      ...message(display),
      runConfig: {
        custom: {
          moldy_refs: {
            version: 1,
            bindings: [{ key: 'r0', kind: 'agent', id, revision: '1' }],
            segments: [{ ref: 'r0', display }],
          },
        },
      },
    })
    expect(queue.getSnapshot().rejectedSubmission).toBeNull()
    expect(JSON.stringify(queue.getSnapshot())).not.toContain(display)
    expect(JSON.stringify(queue.getSnapshot())).not.toContain(id)
    expect(submit).toHaveBeenCalledTimes(1)
  })

  it('surfaces rejection without an optimistic queued or applied item', async () => {
    submit.mockRejectedValue(new Error('queue rejected'))
    vi.mocked(api.list).mockResolvedValue(queueList([]))
    const queue = createServerMessageQueue({
      conversationId: 'conversation-1',
      api,
      submit,
      createRequestId: () => 'request-rejected',
      onClaimedRun,
    })

    await queue.enqueue(message('rejected'))

    expect(queue.adapter.items).toEqual([])
    expect(queue.getSnapshot().lastOperation).toEqual({
      kind: 'failed',
      requestId: 'request-rejected',
      message: 'queue rejected',
    })
    expect(queue.getSnapshot()).toMatchObject({
      rejectedSubmission: {
        message: expect.objectContaining({
          content: [{ type: 'text', text: 'rejected' }],
        }),
        strategy: 'enqueue',
      },
    })
    expect(submit).toHaveBeenCalledOnce()
  })

  it('keeps an accepted queue result when follow-up reconciliation fails', async () => {
    const pending = queuedInput()
    submit.mockResolvedValue({
      inputId: pending.id,
      inputStatus: 'pending',
      revision: 1,
      position: 1,
    })
    vi.mocked(api.list).mockRejectedValue(new Error('reload unavailable'))
    const queue = createServerMessageQueue({
      conversationId: 'conversation-1',
      api,
      submit,
      createRequestId: () => 'request-accepted',
      onClaimedRun,
    })

    await queue.enqueue(message('accepted'))

    expect(queue.getSnapshot()).toMatchObject({
      lastOperation: {
        kind: 'queued',
        requestId: 'request-accepted',
        inputId: 'input-1',
      },
      reconciliationError: 'reload unavailable',
    })
  })

  it('reconciles an uncertain submit failure by client request id without restoring or resending', async () => {
    const accepted = queuedInput({
      status: 'claimed',
      run_id: 'run-reconciled',
      revision: 2,
      client_request_id: 'request-uncertain',
    })
    submit.mockRejectedValue(new TypeError('network response lost'))
    vi.mocked(api.list).mockResolvedValue(queueList([accepted]))
    const queue = createServerMessageQueue({
      conversationId: 'conversation-1',
      api,
      submit,
      createRequestId: () => 'request-uncertain',
      onClaimedRun,
    })

    await queue.enqueue(message('accepted despite lost response', ['attachment-1']))

    expect(submit).toHaveBeenCalledOnce()
    expect(onClaimedRun).toHaveBeenCalledExactlyOnceWith('run-reconciled')
    expect(queue.getSnapshot()).toMatchObject({
      lastOperation: {
        kind: 'applied',
        requestId: 'request-uncertain',
        inputId: 'input-1',
        runId: 'run-reconciled',
      },
      rejectedSubmission: null,
    })
  })

  it('reconciles one intentional retry by its exact request id without submitting', async () => {
    const claimed = queuedInput({
      id: 'input-retry',
      client_request_id: 'retry-request-1',
      status: 'claimed',
      run_id: 'run-retry',
    })
    vi.mocked(api.list).mockResolvedValue(queueList([claimed]))
    const queue = createServerMessageQueue({
      conversationId: 'conversation-1',
      api,
      submit,
      createRequestId: () => 'unused',
      onClaimedRun,
    })

    await expect(queue.reconcileRequest('retry-request-1')).resolves.toEqual(claimed)
    expect(api.list).toHaveBeenCalledExactlyOnceWith('conversation-1')
    expect(submit).not.toHaveBeenCalled()
    expect(onClaimedRun).toHaveBeenCalledExactlyOnceWith('run-retry')
  })

  it('keeps the external-store snapshot referentially stable between changes', async () => {
    vi.mocked(api.list).mockResolvedValue(queueList([]))
    const queue = createServerMessageQueue({
      conversationId: 'conversation-1',
      api,
      submit,
      createRequestId: () => 'unused',
      onClaimedRun,
    })

    const initial = queue.getSnapshot()
    expect(queue.getSnapshot()).toBe(initial)

    await queue.refresh()
    expect(queue.getSnapshot()).not.toBe(initial)
    expect(queue.getSnapshot()).toBe(queue.getSnapshot())
  })
})
