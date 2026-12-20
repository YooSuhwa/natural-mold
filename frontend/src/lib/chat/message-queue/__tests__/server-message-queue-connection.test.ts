import type { AppendMessage } from '@assistant-ui/react'
import { describe, expect, it, vi } from 'vitest'

import { waitForChatQueueReceipt } from '@/lib/ag-ui/chat-queue-receipt'
import type { ConversationRunInput } from '@/lib/api/conversation-run-inputs'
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
import type { ServerMessageQueueOptions } from '../server-message-queue-contract'
import { message, queuedInput, queueList } from './server-message-queue-test-fixtures'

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

describe('server message queue: a queued input whose wait ended it (2-4)', () => {
  function waitingQueue() {
    const waiting = queuedInput({ connection_wait: { wait_id: 'wait-1', status: 'waiting' } })
    const api: ServerMessageQueueApi = {
      list: vi.fn().mockResolvedValue(queueList([waiting])),
      edit: vi.fn(),
      remove: vi.fn(),
      reorder: vi.fn(),
      promote: vi.fn(),
      resume: vi.fn(),
    }
    const queue = createServerMessageQueue({
      conversationId: 'conversation-1',
      api,
      submit: vi.fn().mockResolvedValue({
        inputId: waiting.id,
        inputStatus: 'pending',
        revision: 1,
        position: 1,
      }),
      createRequestId: () => 'request-1',
      onClaimedRun: vi.fn(),
    })
    return { queue, api, waiting }
  }

  it.each(['canceled', 'failed'] as const)(
    'stops waiting for a claim once the input is listed as %s',
    async (status) => {
      const { queue, api, waiting } = waitingQueue()
      await queue.enqueue(message('이번 주 일정 정리해 줘'))
      expect(queue.getSnapshot().lastOperation).toMatchObject({
        kind: 'queued',
        inputId: waiting.id,
      })
      expect(shouldRouteComposerToServerQueue(queue.getSnapshot(), false)).toBe(true)

      vi.mocked(api.list).mockResolvedValue(
        queueList([{ ...waiting, status, connection_wait: null }]),
      )
      await queue.refresh()
      expect(queue.getSnapshot().lastOperation).toEqual({
        kind: 'settled',
        requestId: 'request-1',
        inputId: waiting.id,
      })
      expect(shouldRouteComposerToServerQueue(queue.getSnapshot(), false)).toBe(false)
    },
  )

  it('stops waiting for a claim once the waiting input is deleted from the queue', async () => {
    const { queue, api, waiting } = waitingQueue()
    vi.mocked(api.remove).mockResolvedValue({
      ...waiting,
      status: 'canceled',
      connection_wait: null,
    })
    await queue.enqueue(message('이번 주 일정 정리해 줘'))
    await queue.remove(waiting.id)
    expect(queue.getSnapshot().lastOperation).toEqual({
      kind: 'settled',
      requestId: 'request-1',
      inputId: waiting.id,
    })
  })
})

describe('server message queue: an input failed before a queue read saw it claimed (2-3, 2-A9, 2-A29)', () => {
  const sent = queuedInput()
  const failed = queuedInput({
    status: 'failed',
    run_id: 'run-failed',
    claimed_at: '2026-12-12T09:10:00Z',
  })
  const behind = queuedInput({ id: 'input-behind', client_request_id: 'request-2', position: 2 })
  const older = queuedInput({
    id: 'input-older',
    client_request_id: 'request-older',
    status: 'failed',
    run_id: 'run-older',
    claimed_at: '2026-12-12T09:00:00Z',
  })

  function sendingQueue(listed: readonly ConversationRunInput[] = []) {
    const api: ServerMessageQueueApi = {
      list: vi.fn().mockResolvedValue(queueList(listed)),
      edit: vi.fn(),
      remove: vi.fn(),
      reorder: vi.fn(),
      promote: vi.fn(),
      resume: vi.fn(),
    }
    const submit = vi.fn<ServerMessageQueueOptions['submit']>()
    const onClaimedRun = vi.fn<(runId: string) => void>()
    const queue = createServerMessageQueue({
      conversationId: 'conversation-1',
      api,
      submit,
      createRequestId: () => 'request-1',
      onClaimedRun,
    })
    const listNext = (rows: readonly ConversationRunInput[]) =>
      vi.mocked(api.list).mockResolvedValue(queueList(rows))
    return { queue, submit, onClaimedRun, listNext }
  }

  it('follows the failed run of the input it sent once, then stops waiting for a claim', async () => {
    const { queue, submit, onClaimedRun, listNext } = sendingQueue()
    submit.mockImplementation(async () => {
      listNext([sent])
      return { inputId: sent.id, inputStatus: 'pending', revision: 1, position: 1 }
    })
    await queue.enqueue(message('이번 주 일정 정리해 줘'))
    expect(queue.getSnapshot().lastOperation).toMatchObject({ kind: 'queued', inputId: sent.id })

    listNext([failed])
    await queue.refresh()
    await queue.refresh()
    expect(onClaimedRun).toHaveBeenCalledExactlyOnceWith('run-failed')
    expect(queue.getSnapshot().lastOperation).toEqual({
      kind: 'settled',
      requestId: 'request-1',
      inputId: sent.id,
    })
    expect(shouldRouteComposerToServerQueue(queue.getSnapshot(), false)).toBe(false)
  })

  it('follows the failed run of an input it finds by its request id after the send response was lost', async () => {
    const { queue, submit, onClaimedRun, listNext } = sendingQueue()
    submit.mockImplementation(async () => {
      listNext([failed])
      throw new TypeError('response lost')
    })
    await queue.enqueue(message('이번 주 일정 정리해 줘'))
    expect(onClaimedRun).toHaveBeenCalledExactlyOnceWith('run-failed')
    expect(queue.getSnapshot()).toMatchObject({
      lastOperation: { kind: 'settled', requestId: 'request-1', inputId: failed.id },
      rejectedSubmission: null,
    })
  })

  it('never follows failed inputs that another send left behind', async () => {
    const { queue, submit, onClaimedRun, listNext } = sendingQueue([older])
    await queue.refresh()
    expect(onClaimedRun).not.toHaveBeenCalled()

    submit.mockImplementation(async () => {
      listNext([older, sent])
      return { inputId: sent.id, inputStatus: 'pending', revision: 1, position: 1 }
    })
    await queue.enqueue(message('이번 주 일정 정리해 줘'))
    expect(onClaimedRun).not.toHaveBeenCalled()

    listNext([older, failed])
    await queue.refresh()
    expect(onClaimedRun).toHaveBeenCalledExactlyOnceWith('run-failed')
  })

  it('follows the failed run of an input it queued earlier, after it queued another one behind it (2-A9)', async () => {
    const { queue, submit, onClaimedRun, listNext } = sendingQueue()
    submit
      .mockImplementationOnce(async () => {
        listNext([sent])
        return { inputId: sent.id, inputStatus: 'pending', revision: 1, position: 1 }
      })
      .mockImplementationOnce(async () => {
        listNext([sent, behind])
        return { inputId: behind.id, inputStatus: 'pending', revision: 1, position: 2 }
      })
    await queue.enqueue(message('이번 주 일정 정리해 줘'), 'request-1')
    await queue.enqueue(message('표로 정리해 줘'), 'request-2')
    expect(queue.getSnapshot().lastOperation).toMatchObject({ kind: 'queued', inputId: behind.id })

    listNext([failed, behind])
    await queue.refresh()
    await queue.refresh()
    expect(onClaimedRun).toHaveBeenCalledExactlyOnceWith('run-failed')
    expect(queue.getSnapshot().lastOperation).toMatchObject({ kind: 'queued', inputId: behind.id })
  })

  it('follows the failed run of an input another tab queued, once it fails between two reads', async () => {
    const { queue, onClaimedRun, listNext } = sendingQueue([sent, behind])
    await queue.refresh()
    listNext([failed, behind])
    await queue.refresh()
    await queue.refresh()
    expect(onClaimedRun).toHaveBeenCalledExactlyOnceWith('run-failed')
  })

  it('follows the failed run of a retry the server started after the last read, never the run it retried (2-A29)', async () => {
    const retried = queuedInput({
      id: 'input-retry',
      client_request_id: 'agui-retry:input-1',
      status: 'failed',
      run_id: 'run-retry',
      claimed_at: '2026-12-12T09:11:00Z',
    })
    const { queue, onClaimedRun, listNext } = sendingQueue([failed])
    await queue.refresh()
    expect(onClaimedRun).not.toHaveBeenCalled()

    listNext([failed, retried])
    await queue.refresh()
    await queue.refresh()
    expect(onClaimedRun).toHaveBeenCalledExactlyOnceWith('run-retry')
  })
})

it('keeps an unlinked main tool request out of failed or replayable submissions', async () => {
  const { queue, api } = queueWith(
    new ApiError(409, 'MOLDY_LINK_REQUIRED', 'Review tool', { position: 0 }),
  )
  await queue.enqueue(message('/weather 내일 날씨'))
  await expect(
    waitForChatQueueReceipt(queue, 'request-1', new AbortController().signal),
  ).rejects.toMatchObject({ code: CONNECTION_REQUIRED_OPERATION })
  expect(queue.getSnapshot().rejectedSubmission).toBeNull()
  expect(api.list).not.toHaveBeenCalled()
})
