import { ApiError } from '@/lib/api/errors'
import type { AppendMessage } from '@assistant-ui/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import {
  createServerMessageQueue,
  shouldRouteComposerToServerQueue,
  type QueueRunStartAcceptance,
  type ServerMessageQueueApi,
} from '../server-message-queue'
import { message, queuedInput, queueList } from './server-message-queue-test-fixtures'

describe('createServerMessageQueue mutations', () => {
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

  beforeEach(() => {
    vi.clearAllMocks()
  })

  it.each([null, 'af639266-9cce-4ef6-9b85-b0ab04d306f7'])(
    'binds the current main and explicit predecessor %s without legacy fallback',
    async (predecessor) => {
      const main = {
        main_conversation_id: crypto.randomUUID(),
        main_generation: 2,
        context_revision: 3,
        checkpoint_id: null,
      }
      const row = queuedInput({
        protected_text_actions: ['queue_edit', 'promote'],
        expected_predecessor_run_id: predecessor,
        attachment_ids: [],
      })
      vi.mocked(api.list).mockResolvedValue(queueList([row]))
      vi.mocked(api.edit).mockResolvedValue({ ...row, revision: row.revision + 1 })
      vi.mocked(api.promote).mockResolvedValue({ ...row, priority: 100 })
      const queue = createServerMessageQueue({
        conversationId: 'conversation-1',
        api,
        submit,
        onClaimedRun,
        createRequestId: crypto.randomUUID,
        binding: {
          executionId: 'conversation-1',
          main,
          actions: ['queue_edit', 'promote'],
          refresh: vi.fn(),
        },
      })
      await queue.refresh()
      await queue.edit(row.id, message('corrected'))
      expect(api.edit).toHaveBeenCalledWith(
        'conversation-1',
        row.id,
        expect.objectContaining({
          main,
          actionId: expect.any(String),
          expectedRevision: row.revision,
        }),
      )
      await queue.move(row.id, { lane: 'steer', insertAfter: null })
      expect(api.promote).toHaveBeenCalledWith(
        'conversation-1',
        row.id,
        row.revision + 1,
        undefined,
        { main, actionId: expect.any(String), expectedPredecessorRunId: predecessor },
      )
      vi.mocked(api.list).mockResolvedValue(queueList([queuedInput()]))
      await queue.refresh()
      await queue.edit(row.id, message('another'))
      expect(api.edit).toHaveBeenCalledTimes(1)
    },
  )
  it('never downgrades disabled protected edits or promotions to legacy requests', async () => {
    vi.mocked(api.list).mockResolvedValue(queueList([queuedInput({ protected_text_actions: [] })]))
    const queue = createServerMessageQueue({
      conversationId: 'conversation-1',
      api,
      submit,
      createRequestId: () => 'unused',
      onClaimedRun,
    })
    await queue.refresh()
    await queue.edit('input-1', message('change'))
    await queue.move('input-1', { lane: 'steer', insertAfter: null })
    expect(api.edit).not.toHaveBeenCalled()
    expect(api.promote).not.toHaveBeenCalled()
    expect(queue.getSnapshot().lastOperation).toMatchObject({
      kind: 'failed',
      message: 'CONVERSATION_GATE_UNSUPPORTED_FIELD',
    })
  })

  it.each(['refresh', 'resume'] as const)(
    'clears stale rows and ignores delayed writes after a denied %s',
    async (operation) => {
      const row = queuedInput({ protected_text_actions: ['queue_edit'] })
      const denied = new ApiError(503, 'CONVERSATION_GATE_STALE_POLICY', 'hidden')
      vi.mocked(api.list)
        .mockResolvedValueOnce(queueList([row]))
        .mockRejectedValue(denied)
      if (operation === 'resume') vi.mocked(api.resume).mockRejectedValueOnce(denied)
      let finish!: (result: typeof row) => void
      vi.mocked(api.edit).mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            finish = resolve
          }),
      )
      const queue = createServerMessageQueue({
        conversationId: 'conversation-1',
        api,
        submit,
        createRequestId: () => 'unused',
        onClaimedRun,
      })
      await queue.refresh()
      const editing = queue.edit('input-1', message('change'))
      await queue[operation]()
      expect(queue.getSnapshot().items).toEqual([])
      expect(JSON.stringify(queue.getSnapshot())).not.toContain('hidden')
      finish(row)
      await editing
      expect(queue.getSnapshot().items).toEqual([])
      vi.mocked(api.list).mockResolvedValueOnce(queueList([row]))
      await queue.refresh()
      expect(queue.getSnapshot().items).toEqual([row])
    },
  )

  it.each([
    new ApiError(404, 'NOT_FOUND', 'hidden'),
    new ApiError(409, 'no_organization', 'hidden'),
  ])('drops old text on a denied edit without reflecting error bodies (%s)', async (denial) => {
    vi.mocked(api.list).mockResolvedValue(
      queueList([queuedInput({ protected_text_actions: ['queue_edit'] })]),
    )
    vi.mocked(api.edit).mockRejectedValueOnce(denial)
    const queue = createServerMessageQueue({
      conversationId: 'conversation-1',
      api,
      submit,
      createRequestId: () => 'unused',
      onClaimedRun,
    })
    await queue.refresh()
    await queue.edit('input-1', message('change'))
    expect(queue.getSnapshot().items).toEqual([])
    expect(JSON.stringify(queue.getSnapshot())).not.toContain('hidden')
  })

  it('edits, reorders, and removes pending items with their current server revisions', async () => {
    const first = queuedInput({
      resource_context: [
        {
          kind: 'artifact',
          id: '11111111-1111-4111-8111-111111111111',
          version_id: '22222222-2222-4222-8222-222222222222',
          label: 'Pinned artifact',
        },
      ],
      input_payload: {
        messages: [
          {
            role: 'user',
            content: 'queued',
            protocol_context: { opaque: true },
            metadata: { retained: 'server-value' },
          },
        ],
        context: { artifact_ids: ['artifact-1'] },
      },
    })
    const second = queuedInput({
      id: 'input-2',
      client_request_id: 'request-2',
      position: 2,
      input_payload: { messages: [{ role: 'user', content: 'second' }] },
    })
    vi.mocked(api.list).mockResolvedValue(queueList([first, second]))
    vi.mocked(api.edit).mockResolvedValue({ ...first, revision: 2 })
    vi.mocked(api.reorder).mockResolvedValue([
      { ...second, position: 1, revision: 2 },
      { ...first, position: 2, revision: 2 },
    ])
    vi.mocked(api.remove).mockResolvedValue({ ...first, status: 'canceled', revision: 3 })
    const queue = createServerMessageQueue({
      conversationId: 'conversation-1',
      api,
      submit,
      createRequestId: () => 'unused',
      onClaimedRun,
    })
    await queue.refresh()

    await queue.edit('input-1', message('edited', ['new-attachment-must-not-replace']))
    await queue.move('input-1', { lane: 'queue', insertAfter: 'input-2' })
    await queue.remove('input-1')

    expect(api.edit).toHaveBeenCalledWith('conversation-1', 'input-1', {
      expectedRevision: 1,
      input: {
        context: { artifact_ids: ['artifact-1'] },
        messages: [
          {
            role: 'user',
            content: [{ type: 'text', text: 'edited' }],
            protocol_context: { opaque: true },
            metadata: {
              retained: 'server-value',
              context: [{ kind: 'artifact', id: 'artifact-1' }],
            },
          },
        ],
        resource_context: [
          {
            kind: 'artifact',
            id: '11111111-1111-4111-8111-111111111111',
            version_id: '22222222-2222-4222-8222-222222222222',
            label: 'Pinned artifact',
          },
        ],
      },
    })
    expect(api.reorder).toHaveBeenCalledWith('conversation-1', [
      { id: 'input-2', revision: 1 },
      { id: 'input-1', revision: 2 },
    ])
    expect(api.remove).toHaveBeenCalledWith('conversation-1', 'input-1', 2)
  })

  it('uses interrupt only for explicit new steer and promotes an existing item by revision', async () => {
    const pending = queuedInput()
    vi.mocked(api.list).mockResolvedValue(queueList([pending]))
    vi.mocked(api.promote).mockResolvedValue({ ...pending, priority: 100, revision: 2 })
    submit.mockResolvedValue({
      inputId: 'input-new-steer',
      inputStatus: 'pending',
      revision: 1,
      position: 2,
    })
    const queue = createServerMessageQueue({
      conversationId: 'conversation-1',
      api,
      submit,
      createRequestId: () => 'request-new-steer',
      onClaimedRun,
    })
    await queue.refresh()

    await queue.steer(message('new steer'))
    await queue.move('input-1', { lane: 'steer', insertAfter: null })

    expect(submit).toHaveBeenCalledOnce()
    expect(submit).toHaveBeenCalledWith(expect.any(Object), {
      strategy: 'interrupt',
      requestId: 'request-new-steer',
    })
    expect(api.promote).toHaveBeenCalledWith('conversation-1', 'input-1', 1)
  })

  it('reconciles paused reload and explicit resume from server state', async () => {
    const pending = queuedInput()
    vi.mocked(api.list).mockResolvedValue(queueList([pending], true))
    vi.mocked(api.resume).mockResolvedValue(queueList([pending], false))
    const queue = createServerMessageQueue({
      conversationId: 'conversation-1',
      api,
      submit,
      createRequestId: () => 'unused',
      onClaimedRun,
    })

    await queue.refresh()
    expect(queue.getSnapshot().queuePaused).toBe(true)
    await queue.resume()

    expect(api.resume).toHaveBeenCalledWith('conversation-1')
    expect(queue.getSnapshot().queuePaused).toBe(false)
  })
})

describe('shouldRouteComposerToServerQueue', () => {
  const idleSnapshot = {
    queuePaused: false,
    items: [],
    lastOperation: { kind: 'idle' as const },
    reconciliationError: null,
    rejectedSubmission: null,
  }

  it('keeps an idle empty composer on the official run submission path', () => {
    expect(shouldRouteComposerToServerQueue(idleSnapshot, false)).toBe(false)
  })

  it('uses the durable queue while a run or pending input needs queue semantics', () => {
    expect(shouldRouteComposerToServerQueue(idleSnapshot, true)).toBe(true)
    expect(
      shouldRouteComposerToServerQueue({ ...idleSnapshot, items: [queuedInput()] }, false),
    ).toBe(true)
    expect(shouldRouteComposerToServerQueue({ ...idleSnapshot, queuePaused: true }, false)).toBe(
      true,
    )
  })

  it('does not trap later idle sends on a completed applied operation', () => {
    expect(
      shouldRouteComposerToServerQueue(
        {
          ...idleSnapshot,
          items: [queuedInput({ status: 'claimed', run_id: 'run-1' })],
          lastOperation: {
            kind: 'applied',
            requestId: 'request-1',
            inputId: 'input-1',
            runId: 'run-1',
          },
        },
        false,
      ),
    ).toBe(false)
  })
})
