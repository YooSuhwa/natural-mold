import type { AppendMessage } from '@assistant-ui/react'
import { describe, expect, it, vi } from 'vitest'

import { waitForChatQueueReceipt } from '@/lib/ag-ui/chat-queue-receipt'
import { ApiError } from '@/lib/api/errors'
import { wireRequirement } from '@/lib/chat/__tests__/connection-requirement-fixtures'
import {
  CONNECTION_REQUIRED_OPERATION,
  isConnectionRequiredFailure,
} from '@/lib/chat/connection-required-signal'

import {
  createServerMessageQueue,
  shouldRouteComposerToServerQueue,
  type QueueRunStartAcceptance,
  type ServerMessageQueueApi,
} from '../server-message-queue'
import { message } from './server-message-queue-test-fixtures'

function queueWith(error: unknown) {
  const submit = vi
    .fn<
      (
        message: AppendMessage,
        options: { strategy: 'enqueue' | 'interrupt'; requestId: string },
      ) => Promise<QueueRunStartAcceptance>
    >()
    .mockRejectedValue(error)
  const api: ServerMessageQueueApi = {
    list: vi.fn(),
    edit: vi.fn(),
    remove: vi.fn(),
    reorder: vi.fn(),
    promote: vi.fn(),
    resume: vi.fn(),
  }
  const queue = createServerMessageQueue({
    conversationId: 'conversation-1',
    api,
    submit,
    createRequestId: () => 'request-1',
    onClaimedRun: vi.fn(),
  })
  return { queue, api }
}

describe('server message queue: start-stage connection refusal (1-A4)', () => {
  it('ends the request as a final refusal the composer can tell apart, with no rejected row', async () => {
    const details = { connection: { requirements: [wireRequirement()] } }
    const { queue, api } = queueWith(
      new ApiError(409, 'credential_binding_required', 'Connect first', details),
    )
    await queue.enqueue(message('이번 주 일정 정리해 줘'))

    const receipt = waitForChatQueueReceipt(queue, 'request-1', new AbortController().signal)
    await expect(receipt).rejects.toMatchObject({ code: CONNECTION_REQUIRED_OPERATION })
    await receipt.catch((error: unknown) => expect(isConnectionRequiredFailure(error)).toBe(true))
    expect(queue.getSnapshot()).toMatchObject({
      lastOperation: {
        kind: 'failed',
        requestId: 'request-1',
        message: CONNECTION_REQUIRED_OPERATION,
      },
      rejectedSubmission: null,
    })
    // Nothing was stored: no reconciliation, and later sends are not forced into the queue.
    expect(api.list).not.toHaveBeenCalled()
    expect(shouldRouteComposerToServerQueue(queue.getSnapshot(), false)).toBe(false)
  })

  it('keeps today’s rejected-row handling for a refusal without details.connection (1-A18)', async () => {
    const { queue, api } = queueWith(
      new ApiError(409, 'credential_binding_required', 'Connect first', {}),
    )
    vi.mocked(api.list).mockResolvedValue({ queue_paused: false, items: [] })
    await queue.enqueue(message('이번 주 일정 정리해 줘'))
    const receipt = waitForChatQueueReceipt(queue, 'request-1', new AbortController().signal)
    await expect(receipt).rejects.toThrow('The chat input has not been confirmed.')
    await receipt.catch((error: unknown) => expect(isConnectionRequiredFailure(error)).toBe(false))
    expect(queue.getSnapshot().rejectedSubmission).not.toBeNull()
    expect(api.list).toHaveBeenCalled()
  })
})
