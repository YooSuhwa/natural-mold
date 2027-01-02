import { EventType } from '@ag-ui/core'
import { describe, expect, it, vi } from 'vitest'
import { ApiError } from '@/lib/api/errors'
import { beginOrgSwitch, finishOrgSwitch } from '@/lib/org-scope/org-scope-signal'
import { createAgUiChatSession } from '../chat-history'
import { parseWireChatSnapshot, type WireChatSnapshot } from '../chat-history-types'
import { appendAgUiTurn, canAppendAgUiTurn } from '../chat-turn-delta'

const threadId = '9a28c114-5ba9-4208-b511-a191e59ee1f4'
const physical = '3d32c52f-8020-4e32-a0ba-dd86e469a46a'

function snapshot(fields: Record<string, unknown> = {}) {
  return parseWireChatSnapshot(
    {
      threadId,
      protocolVersion: '1.0',
      projectionVersion: '1',
      checkpointId: null,
      activeTipMessageId: null,
      activeRunId: null,
      physicalRunId: null,
      interruptRunId: null,
      physicalInterruptRunId: null,
      cursor: null,
      messages: [],
      messageLinks: [],
      interrupts: [],
      subagents: [],
      ...fields,
    },
    threadId,
  )
}

type ReadSnapshot = (signal?: AbortSignal) => Promise<WireChatSnapshot>

function sessionFor(readSnapshot: ReadSnapshot) {
  return createAgUiChatSession({
    conversationId: threadId,
    readSnapshot,
    getServerMessages: () => [],
  })
}

function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (reason: Error) => void
  const promise = new Promise<T>((done, fail) => {
    resolve = done
    reject = fail
  })
  return { promise, resolve, reject }
}

function activity(messageId: string) {
  return {
    type: EventType.ACTIVITY_SNAPSHOT,
    activityType: 'moldy.compaction',
    messageId,
    content: { state: 'running' },
  }
}

describe('AG-UI history session', () => {
  it('revalidates only the visible pages on focus and keeps the next cursor', async () => {
    const page = (id: string, previous: string | null, before: string | null) => ({
      snapshot: snapshot({
        checkpointId: 'head',
        activeTipMessageId: id,
        approvalDecisions: [
          {
            messageId: id,
            toolCallId: 'call-' + id,
            physicalRunId: physical,
            interruptId: 'approval-' + id,
            actionIndex: 0,
            decision: 'approve',
          },
        ],
        messages: [{ id, role: 'user', content: id }],
        messageLinks: [
          { messageId: id, parentMessageId: null, uiMessageId: id, physicalRunId: physical },
        ],
        display: { messages: [], conversation_source: 'ui', total_estimated_cost: 0 },
      }),
      before,
      olderCursor: previous ? id : null,
      olderTipMessageId: previous,
    })
    const readSnapshot = vi.fn<ReadSnapshot>()
    const readHistoryPage = vi.fn(async (before: string | null) =>
      before === null ? page('third', 'second', null) : page('second', 'first', 'third'),
    )
    const session = createAgUiChatSession({
      conversationId: threadId,
      readSnapshot,
      readHistoryPage,
      getServerMessages: () => [],
    })
    await session.refreshRepository({ initial: true })
    await session.refreshRepository({ olderCursor: 'third' })
    readHistoryPage.mockClear()
    await session.refreshRepository({ keepWindow: true })
    expect(readSnapshot).not.toHaveBeenCalled()
    expect(readHistoryPage.mock.calls.map(([cursor]) => cursor)).toEqual([null, 'third'])
    expect(session.getSnapshot().snapshot?.messages.map(({ id }) => id)).toEqual([
      'second',
      'third',
    ])
    expect(
      session.getSnapshot().snapshot?.approvalDecisions?.map((item) => item.messageId),
    ).toEqual(['second', 'third'])
    expect(session.getSnapshot().olderCursor).toBe('second')
    const protectedPage = page('first', null, 'second')
    protectedPage.snapshot.outputPolicyVersion = 'b'.repeat(64)
    readHistoryPage.mockResolvedValueOnce(protectedPage)
    const next = deferred<WireChatSnapshot>()
    readSnapshot.mockReturnValueOnce(next.promise)
    const reloading = session.refreshRepository({ olderCursor: 'second' })
    await vi.waitFor(() =>
      expect(session.getSnapshot()).toMatchObject({ readPaused: true, snapshot: null }),
    )
    next.resolve(snapshot({ outputPolicyVersion: 'b'.repeat(64) }))
    await reloading
    expect(readSnapshot).toHaveBeenCalledOnce()
    expect(session.getSnapshot().snapshot?.messages).toEqual([])
    session.dispose()
  })

  it('appends a committed turn to the loaded branch and falls back on a stale base', async () => {
    const display = {
      conversation_source: 'ui',
      total_estimated_cost: 0,
      messages: [],
    }
    function savedTurn(prefix: string, parent: string | null) {
      const messages = [
        { id: prefix + '-user', role: 'user', content: 'Question ' + prefix },
        { id: prefix + '-answer', role: 'assistant', content: 'Answer ' + prefix },
      ]
      return {
        messages,
        messageLinks: messages.map((message, index) => ({
          messageId: message.id,
          uiMessageId: message.id + '-ui',
          physicalRunId: physical,
          checkpointId: prefix,
          parentMessageId: index ? messages[0].id : parent,
        })),
        display: {
          ...display,
          messages: messages.map((message) => ({
            id: message.id + '-ui',
            role: message.role,
            conversation_id: threadId,
            created_at: '2026-12-01T00:00:00Z',
          })),
        },
      }
    }
    const initial = snapshot({
      ...savedTurn('before', null),
      checkpointId: 'before',
      activeTipMessageId: 'before-answer',
    })
    const runId = 'last-run'
    const added = savedTurn('after', null)
    const turn = {
      ...snapshot(),
      ...added,
      display: { ...added.display, latest_run: { id: physical } },
      checkpointId: 'after',
      activeTipMessageId: 'after-answer',
      runStatus: 'completed',
      runId,
      latestPhysicalRunId: physical,
      cursor: 'committed-cursor',
    }
    const protectedTurn = { ...turn, outputPolicyVersion: 'a'.repeat(64) }
    const delta = { afterCheckpointId: 'before', turn: protectedTurn }
    expect(() => appendAgUiTurn(delta, initial, runId, [])).toThrow()
    const protectedBase = { ...initial, outputPolicyVersion: protectedTurn.outputPolicyVersion }
    expect(canAppendAgUiTurn(protectedBase)).toBe(true)
    expect(
      canAppendAgUiTurn({
        ...protectedBase,
        messageLinks: protectedBase.messageLinks.map((link) =>
          link.messageId === 'before-user'
            ? { ...link, referenceLabels: [{ kind: 'file', label: 'prior.txt' }] }
            : link,
        ),
      }),
    ).toBe(false)
    const previousRow = initial.display?.messages[0]
    if (!previousRow) throw new Error('Missing fixture row')
    const staleRow = { ...previousRow, content: 'unverified sidecar text' }
    const appended = appendAgUiTurn(delta, protectedBase, runId, [staleRow])
    expect(appended.display?.messages[0]).toEqual(initial.display?.messages[0])
    expect(() => appendAgUiTurn({ ...delta, turn }, protectedBase, runId, [])).toThrow()
    const readSnapshot = vi.fn().mockResolvedValue(initial)
    const readTurnDelta = vi
      .fn()
      .mockResolvedValueOnce({ afterCheckpointId: 'before', turn })
      .mockResolvedValueOnce({ afterCheckpointId: 'before', turn })
    const session = createAgUiChatSession({
      conversationId: threadId,
      readSnapshot,
      readTurnDelta,
      getServerMessages: () => [],
    })
    await session.history.load()
    const repository = await session.refreshRepository({ turnRunId: runId })
    expect(readSnapshot).toHaveBeenCalledOnce()
    expect(repository.messages.map((row) => [row.message.id, row.parentId])).toEqual([
      ['before-user', null],
      ['before-answer', 'before-user'],
      ['after-user', 'before-answer'],
      ['after-answer', 'after-user'],
    ])
    expect(session.getSnapshot().snapshot?.cursor).toBe('committed-cursor')

    await session.refreshRepository({ turnRunId: 'another-run' })
    expect(readSnapshot).toHaveBeenCalledTimes(2)
    expect(session.getSnapshot().snapshot?.checkpointId).toBe('before')
    session.dispose()
  })

  it('keeps the chat on screen while the full history replaces a refused turn read', async () => {
    const chat = (checkpointId: string) =>
      snapshot({
        checkpointId,
        display: { conversation_source: 'ui', messages: [], total_estimated_cost: 0 },
      })
    const full = deferred<WireChatSnapshot>()
    const readSnapshot = vi
      .fn<ReadSnapshot>()
      .mockResolvedValueOnce(chat('two turns ago'))
      .mockReturnValueOnce(full.promise)
    const readTurnDelta = vi
      .fn()
      .mockRejectedValue(new ApiError(409, 'AG_UI_SNAPSHOT_REQUIRED', 'Read the full history'))
    const session = createAgUiChatSession({
      conversationId: threadId,
      readSnapshot,
      readTurnDelta,
      getServerMessages: () => [],
    })
    await session.history.load()
    const reading = session.refreshRepository({ turnRunId: 'latest-run' })
    await vi.waitFor(() => expect(readSnapshot).toHaveBeenCalledTimes(2))
    expect(readTurnDelta).toHaveBeenCalledOnce()
    expect(session.getSnapshot()).toMatchObject({
      readPaused: false,
      snapshot: { checkpointId: 'two turns ago' },
    })
    full.resolve(chat('latest'))
    await reading
    expect(session.getSnapshot().snapshot?.checkpointId).toBe('latest')
    session.dispose()
  })

  it('reads the full history after a completed turn with a tool call', async () => {
    const readSnapshot = vi.fn().mockResolvedValue(
      snapshot({
        display: { conversation_source: 'ui', messages: [], total_estimated_cost: 0 },
      }),
    )
    const readTurnDelta = vi.fn()
    const session = createAgUiChatSession({
      conversationId: threadId,
      readSnapshot,
      readTurnDelta,
      getServerMessages: () => [],
    })
    await session.history.load()
    const runId = 'run-with-tool'
    session.onRunAccepted({ runId, physicalRunId: physical })
    const reader = { source: 'run' as const, runId }
    session.onPublicEvent(
      { type: EventType.TOOL_CALL_START, toolCallId: 'read', toolCallName: 'read_file' },
      reader,
    )
    session.onPublicEvent(
      { type: EventType.RUN_FINISHED, runId, outcome: { type: 'success' } },
      reader,
    )
    await session.refreshRepository({ turnRunId: session.getSnapshot().followupRunId ?? undefined })
    expect(readTurnDelta).not.toHaveBeenCalled()
    expect(readSnapshot).toHaveBeenCalledTimes(2)
    session.dispose()
  })

  it('keeps the document recovery actions without a second generic retry notice', async () => {
    const session = sessionFor(
      vi.fn().mockResolvedValue(
        snapshot({
          failedPhysicalRunId: physical,
          latestPhysicalRunId: physical,
          runStatus: 'failed',
          errorCode: 'document_input_incomplete',
        }),
      ),
    )
    expect((await session.refreshRepository()).messages).toEqual([])
    session.dispose()
  })

  it.each(['moldy_input_limit_missing', 'moldy_input_limit_exceeded'])(
    'keeps only the public %s reason across a stream failure and reload',
    async (errorCode) => {
      const stream = sessionFor(async () =>
        snapshot({ activeRunId: 'active', physicalRunId: physical }),
      )
      await stream.history.load()
      stream.onPublicEvent(
        { type: EventType.RUN_ERROR, code: errorCode, message: 'private diagnostic' },
        { source: 'attach', runId: 'active' },
      )
      expect(stream.getSnapshot()).toMatchObject({
        recoveryError: errorCode,
        failedPhysicalRunId: physical,
        activeRunId: null,
        terminalSequence: 1,
      })
      stream.dispose()
      const restored = sessionFor(async () =>
        snapshot({
          failedPhysicalRunId: physical,
          latestPhysicalRunId: physical,
          runStatus: 'failed',
          errorCode,
        }),
      )
      const [notice] = (await restored.refreshRepository()).messages
      expect(notice.message.metadata.custom).toMatchObject({
        terminalNotice: 'failed',
        recoveryError: errorCode,
      })
      expect(restored.getSnapshot().recoveryError).toBe(errorCode)
      restored.dispose()
    },
  )

  it.each(['provider_budget_exceeded', 'provider_timeout'])(
    'shows the public provider failure %s',
    async (errorCode) => {
      const session = sessionFor(async () =>
        snapshot({
          failedPhysicalRunId: physical,
          latestPhysicalRunId: physical,
          runStatus: 'failed',
          errorCode,
        }),
      )
      const [notice] = (await session.refreshRepository()).messages
      expect(notice.message.metadata.custom.providerFailure).toBe(errorCode)
      session.dispose()
    },
  )

  it('restores a retry anchor only for the latest failed execution on the selected branch', async () => {
    const failure = {
      failedPhysicalRunId: physical,
      latestPhysicalRunId: physical,
      runStatus: 'failed',
      errorCode: 'stream_error',
    }
    const readSnapshot = vi
      .fn()
      .mockResolvedValueOnce(snapshot(failure))
      .mockResolvedValueOnce(snapshot({ ...failure, latestPhysicalRunId: 'other-run' }))
    const session = sessionFor(readSnapshot)
    const failed = await session.refreshRepository()
    const [notice] = failed.messages
    expect(notice.message.id).toBe('moldy-failed-' + physical)
    expect(notice.message.metadata.custom.terminalNotice).toBe('failed')
    expect(failed.headId).toBe(notice.message.id)
    expect((await session.refreshRepository()).messages).toEqual([])
    session.dispose()
  })

  it('captures agent origin separately from ordinary user steers on the live wire', async () => {
    const runId = 'run-for-inbox'
    const session = sessionFor(async () =>
      snapshot({ activeRunId: runId, physicalRunId: physical }),
    )
    await session.history.load()
    const context = { source: 'run' as const, runId }
    for (const [messageId, name] of [
      ['typed', 'moldy_steer'],
      ['agent', 'moldy_inbox_steer'],
    ]) {
      session.onPublicEvent(
        { type: EventType.TEXT_MESSAGE_START, messageId, role: 'user', name },
        context,
      )
    }
    expect([...session.getSnapshot().liveSteerIds]).toEqual(['typed', 'agent'])
    expect([...session.getSnapshot().liveInboxIds]).toEqual(['agent'])
  })

  it('binds queued activities to the first matching claim without reopening a finished run', async () => {
    const session = sessionFor(async () =>
      snapshot({ activeRunId: 'previous-run', physicalRunId: physical }),
    )
    await session.history.load()
    const runId = 'queued-run'
    const context = { source: 'run' as const, runId }
    session.onRunAccepted({ runId, physicalRunId: null })
    session.onPublicEvent({ type: EventType.RUN_STARTED, threadId, runId }, context)
    session.onPublicEvent(activity('queued-activity'), context)
    session.onPublicEvent(
      {
        type: EventType.TOOL_CALL_START,
        toolCallId: 'opaque-queued-tool',
        toolCallName: 'inspect',
        parentMessageId: 'queued-answer',
      },
      context,
    )
    const provisional = session.getSnapshot()
    expect(provisional.activeRunId).toBe(runId)
    expect(provisional.physicalRunId).toBeNull()
    expect(provisional.nativeActivities).toMatchObject([
      { runId, kind: 'tool', toolCallId: 'opaque-queued-tool' },
    ])
    expect(provisional.activities[0]?.physicalRunId).toBeUndefined()
    expect([...provisional.liveActivityIds]).toEqual(['queued-activity'])

    session.onRunClaimed({ runId: 'other-run', physicalRunId: physical })
    expect(session.getSnapshot()).toBe(provisional)
    session.onRunClaimed({ runId, physicalRunId: physical })
    const claimed = session.getSnapshot()
    expect(claimed).toMatchObject({
      activeRunId: runId,
      physicalRunId: physical,
      terminalSequence: 0,
      activities: [{ messageId: 'queued-activity', physicalRunId: physical }],
      nativeActivities: [{ runId: physical, kind: 'tool', toolCallId: 'opaque-queued-tool' }],
    })
    expect([...claimed.liveActivityIds]).toEqual(['queued-activity'])
    session.onRunClaimed({ runId, physicalRunId: physical })
    expect(session.getSnapshot()).toBe(claimed)

    session.onPublicEvent(
      { type: EventType.RUN_FINISHED, threadId, runId, outcome: { type: 'success' } },
      context,
    )
    const finished = session.getSnapshot()
    expect(finished).toMatchObject({ activeRunId: null, physicalRunId: null, terminalSequence: 1 })
    session.onRunClaimed({ runId, physicalRunId: physical })
    expect(session.getSnapshot()).toBe(finished)
    session.dispose()
  })

  it('keeps a late tool card on the answer that issued its public call ID', () => {
    const session = sessionFor(async () => snapshot())
    const context = { source: 'run' as const, runId: 'accepted' }
    const publicCallId = 'tool-' + 'a'.repeat(64)
    session.onRunAccepted({ runId: context.runId, physicalRunId: physical })
    session.onPublicEvent(
      {
        type: EventType.TOOL_CALL_START,
        toolCallId: publicCallId,
        toolCallName: 'show_note',
        parentMessageId: 'tool-owner',
      },
      context,
    )
    session.onPublicEvent(
      {
        type: EventType.TEXT_MESSAGE_START,
        role: 'assistant',
        messageId: 'later-answer',
      },
      context,
    )
    function showCard(messageId: string, binding: Record<string, string>) {
      session.onPublicEvent(
        {
          type: EventType.ACTIVITY_SNAPSHOT,
          messageId,
          activityType: 'moldy.ui_data',
          content: {
            type: 'demo_note',
            props: { text: 'A note' },
            tool_call_id: 'private-provider-id',
            ...binding,
          },
        },
        context,
      )
    }
    showCard('raw-only', { tool_call_id: publicCallId })
    showCard('wrong-answer', {
      public_tool_call_id: publicCallId,
      public_message_id: 'later-answer',
    })
    expect(session.getSnapshot().activities).toEqual([])
    showCard('owned', { public_tool_call_id: publicCallId })
    expect(session.getSnapshot().activities).toMatchObject([
      {
        messageId: 'owned',
        parentMessageId: 'tool-owner',
        physicalRunId: physical,
        content: { public_tool_call_id: publicCallId },
      },
    ])
    expect([...session.getSnapshot().liveActivityIds]).toEqual(['owned'])
    session.dispose()
  })

  it('ignores buffered callbacks from a reader displaced by a newly accepted command', () => {
    const session = sessionFor(async () => snapshot())
    const stale = { source: 'attach' as const, runId: 'previous-run' }
    session.onRunAccepted({ runId: stale.runId, physicalRunId: physical })
    session.onRunAccepted({
      runId: 'current-run',
      physicalRunId: '657a1ce4-3491-43f4-b33e-499e62555d2f',
    })
    const current = session.getSnapshot()
    session.onPublicEvent(activity('delayed-activity'), stale)
    session.onPublicEvent({ type: EventType.RUN_ERROR, code: 'AG_UI_READ_DENIED' }, stale)
    session.onPublicEvent({ type: EventType.RUN_ERROR, code: 'AG_UI_SNAPSHOT_REQUIRED' }, stale)
    expect(session.getSnapshot()).toBe(current)
    session.onPublicEvent(activity('current-activity'), { source: 'run', runId: 'current-run' })
    expect(session.getSnapshot().activities.map(({ messageId }) => messageId)).toEqual([
      'current-activity',
    ])
    session.dispose()
  })

  it.each([
    [404, true],
    [503, false],
  ] as const)(
    'classifies an initial snapshot HTTP %d by its domain status',
    async (status, denied) => {
      const failure = new ApiError(status, 'snapshot_unavailable', 'Unable to read history')
      const session = sessionFor(async () => {
        throw failure
      })
      await expect(session.history.load()).rejects.toBe(failure)
      expect(session.getSnapshot().readDenied).toBe(denied)
      expect(session.getSnapshot().snapshot).toBeNull()
      session.dispose()
    },
  )

  it('names an unchecked tool key as the reason until the conversation can be read', async () => {
    let failure: ApiError | null = new ApiError(503, 'CONVERSATION_KEYS_UNAVAILABLE', 'closed')
    const session = sessionFor(async () => {
      if (failure) throw failure
      return snapshot()
    })
    await session.history.load()
    expect(session.getSnapshot()).toMatchObject({ readPaused: true, keysUnavailable: true })

    failure = new ApiError(503, 'CONVERSATION_GATE_DETECTOR_UNAVAILABLE', 'closed')
    await expect(session.refreshRepository()).rejects.toBe(failure)
    expect(session.getSnapshot()).toMatchObject({ readPaused: true, keysUnavailable: false })

    failure = null
    await session.refreshRepository()
    expect(session.getSnapshot()).toMatchObject({ readPaused: false, keysUnavailable: false })
    session.dispose()
  })

  it('allows one snapshot reconciliation per run and stops reattaching after a second reset', async () => {
    const session = sessionFor(async () =>
      snapshot({ activeRunId: 'active', physicalRunId: physical }),
    )
    await session.history.load()
    const reset = {
      type: EventType.RUN_ERROR,
      code: 'AG_UI_SNAPSHOT_REQUIRED',
      threadId,
      runId: 'active',
    }
    session.onPublicEvent(reset, { source: 'attach' })
    expect(session.getSnapshot()).toMatchObject({ reconcileSequence: 1, attachBlockedRunId: null })
    await session.refreshRepository()
    session.onPublicEvent(reset, { source: 'attach' })
    expect(session.getSnapshot()).toMatchObject({
      reconcileSequence: 1,
      attachBlockedRunId: 'active',
      snapshot: null,
      readPaused: true,
    })
    await session.refreshRepository()
    session.onRunAccepted({ runId: 'next', physicalRunId: physical })
    expect(session.getSnapshot().attachBlockedRunId).toBeNull()
    session.dispose()
  })

  it('reattaches the same run after each new disclosure policy has been confirmed', async () => {
    let version = 'a'.repeat(64)
    const session = sessionFor(async () =>
      snapshot({ activeRunId: 'active', physicalRunId: physical, outputPolicyVersion: version }),
    )
    await session.history.load()
    for (const [index, next] of ['b', 'c'].entries()) {
      session.onPublicEvent(
        { type: EventType.RUN_ERROR, code: 'AG_UI_SNAPSHOT_REQUIRED', threadId, runId: 'active' },
        { source: 'attach' },
      )
      expect(session.getSnapshot()).toMatchObject({
        reconcileSequence: index + 1,
        attachBlockedRunId: null,
      })
      version = next.repeat(64)
      await session.refreshRepository()
    }
    session.dispose()
  })

  it('retires the old organization and cancels a checkpoint retry before its next GET', async () => {
    vi.useFakeTimers()
    const read = vi
      .fn<ReadSnapshot>()
      .mockResolvedValueOnce(snapshot({ checkpointId: 'previous-selection' }))
      .mockRejectedValue(new ApiError(409, 'AG_UI_SNAPSHOT_REQUIRED', 'Selection changed'))
    const session = sessionFor(read)
    try {
      await session.history.load()
      const update = expect(session.refreshRepository()).rejects.toMatchObject({
        name: 'AbortError',
      })
      await vi.advanceTimersByTimeAsync(0)
      expect(read).toHaveBeenCalledTimes(2)
      beginOrgSwitch()
      await update
      await vi.advanceTimersByTimeAsync(5_000)
      expect(read).toHaveBeenCalledTimes(2)
      expect(session.getSnapshot()).toMatchObject({
        readDenied: true,
        snapshot: null,
        interrupts: [],
      })
    } finally {
      session.dispose()
      finishOrgSwitch()
      vi.useRealTimers()
    }
  })

  it('clears the visible conversation immediately on read denial and ignores late events', async () => {
    const session = sessionFor(async () =>
      snapshot({
        messages: [{ role: 'user', id: 'q', content: 'Owned conversation' }],
        messageLinks: [{ messageId: 'q', uiMessageId: 'q' }],
        activeTipMessageId: 'q',
        todos: [{ id: 'todo', content: 'Owned task', status: 'pending' }],
        activeRunId: 'active',
        physicalRunId: physical,
      }),
    )
    await session.history.load()
    session.onPublicEvent(activity('visible'), { source: 'attach' })
    expect(session.getSnapshot().snapshot?.messages).toHaveLength(1)
    expect(session.getSnapshot().activities).toHaveLength(1)
    session.onPublicEvent(
      { type: EventType.RUN_ERROR, code: 'AG_UI_READ_DENIED', threadId, runId: 'active' },
      { source: 'attach' },
    )
    session.onPublicEvent(activity('expired'), { source: 'attach' })
    expect(session.getSnapshot()).toMatchObject({
      readDenied: true,
      snapshot: null,
      activeRunId: null,
      physicalRunId: null,
      activities: [],
      messageLinks: [],
      subagents: [],
      interrupts: [],
      deepAgentsState: { todos: [] },
    })
    session.dispose()
  })

  it.each([
    [true, 'CONVERSATION_GATE_TIMEOUT', false],
    [false, 'CONVERSATION_GATE_TIMEOUT', false],
    [true, 'CONVERSATION_KEYS_UNAVAILABLE', true],
  ])(
    'keeps a failed worker distinct from an interrupted reader (%s, %s)',
    async (reader, code, keysUnavailable) => {
      const session = sessionFor(async () =>
        snapshot({ activeRunId: 'active', physicalRunId: physical }),
      )
      await session.history.load()
      session.onPublicEvent(
        {
          type: EventType.RUN_ERROR,
          code,
          ...(reader && { metadata: { moldy: { readInterrupted: true } } }),
        },
        { source: 'attach', runId: 'active' },
      )
      expect(session.getSnapshot()).toMatchObject({
        readPaused: reader,
        keysUnavailable,
        readDenied: false,
        failedPhysicalRunId: reader ? null : physical,
        terminalSequence: reader ? 0 : 1,
      })
      session.dispose()
    },
  )

  it('lets a pre-command GET finish without overwriting the newly accepted run', async () => {
    const old = deferred<WireChatSnapshot>()
    const settled = snapshot({ runId: 'just-accepted', latestPhysicalRunId: physical })
    const read = vi
      .fn<ReadSnapshot>()
      .mockReturnValueOnce(old.promise)
      .mockResolvedValueOnce(settled)
    const session = sessionFor(read)
    const outOfDate = expect(session.refreshRepository()).rejects.toMatchObject({
      name: 'AbortError',
    })
    session.onRunAccepted({ runId: 'just-accepted', physicalRunId: physical })
    const abortedOnAcceptance = read.mock.calls[0][0]?.aborted
    old.resolve(snapshot())
    await outOfDate
    expect(abortedOnAcceptance).toBe(false)
    expect(session.getSnapshot()).toMatchObject({
      activeRunId: 'just-accepted',
      physicalRunId: physical,
    })
    await session.refreshRepository()
    expect(session.getSnapshot()).toMatchObject({ snapshot: settled, activeRunId: null })
    session.dispose()
  })

  it('restores only public partial output and distinguishes an empty failed run from new input', async () => {
    const partial = {
      text: 'A partial answer',
      truncated: true,
      tools: [{ name: 'read_forecast', state: 'started', args: { note: 'private-tool-input' } }],
    }
    const failure = { failedPhysicalRunId: physical, errorCode: 'partial_model_stream' }
    const read = vi
      .fn<() => Promise<WireChatSnapshot>>()
      .mockResolvedValueOnce(snapshot({ ...failure, partialOutput: partial }))
      .mockResolvedValueOnce(snapshot({ ...failure, partialOutput: null }))
    const session = sessionFor(read)
    await session.history.load()
    expect(session.getSnapshot().partialOutput).toEqual({
      text: 'A partial answer',
      truncated: true,
      tools: [{ name: 'read_forecast', state: 'started' }],
    })
    expect(session.getSnapshot().failedPhysicalRunId).toBe(physical)
    await session.refreshRepository()
    expect(session.getSnapshot().partialOutput).toBeNull()
    session.onRunAccepted({ runId: 'next', physicalRunId: physical })
    expect(session.getSnapshot().failedPhysicalRunId).toBeNull()
    expect(session.getSnapshot().partialOutput).toBeUndefined()
    session.dispose()
  })

  it('stores public and physical run IDs separately and only clears the finished public run', async () => {
    const session = sessionFor(async () =>
      snapshot({ activeRunId: 'public/123', physicalRunId: physical }),
    )
    await session.history.load()
    expect(session.getSnapshot()).toMatchObject({
      activeRunId: 'public/123',
      physicalRunId: physical,
    })
    session.onPublicEvent(
      {
        type: EventType.RUN_FINISHED,
        threadId,
        runId: 'public/stale',
        outcome: { type: 'success' },
      },
      { source: 'attach' },
    )
    expect(session.getSnapshot().activeRunId).toBe('public/123')
    session.onPublicEvent(
      {
        type: EventType.RUN_FINISHED,
        threadId,
        runId: 'public/123',
        outcome: { type: 'success' },
      },
      { source: 'attach' },
    )
    expect(session.getSnapshot().activeRunId).toBeNull()
    session.dispose()
  })

  it('marks activity live only for the current submission and its reattached stream', async () => {
    const session = sessionFor(async () =>
      snapshot({
        messages: [
          {
            id: 'stored',
            role: 'activity',
            activityType: 'moldy.compaction',
            content: { state: 'running' },
          },
        ],
        messageLinks: [
          {
            messageId: 'stored',
            uiMessageId: null,
            runId: 'active',
            physicalRunId: physical,
            parentMessageId: null,
            parentCheckpointId: null,
            checkpointId: null,
          },
        ],
        activeRunId: 'active',
        physicalRunId: physical,
      }),
    )
    await session.history.load()
    expect(session.getSnapshot().liveActivityIds.size).toBe(0)
    session.onPublicEvent(
      { type: EventType.RUN_STARTED, threadId, runId: 'active', protocolVersion: '1.0' },
      { source: 'attach' },
    )
    session.onPublicEvent(activity('replayed'), { source: 'attach' })
    expect(session.getSnapshot().liveActivityIds.size).toBe(0)
    session.onPublicEvent(
      { type: EventType.RUN_FINISHED, threadId, runId: 'active', outcome: { type: 'success' } },
      { source: 'attach' },
    )
    session.onRunAccepted({ runId: 'next', physicalRunId: physical })
    session.onPublicEvent(
      { type: EventType.RUN_STARTED, threadId, runId: 'next', protocolVersion: '1.0' },
      { source: 'run' },
    )
    session.onPublicEvent(activity('new-activity'), { source: 'run' })
    session.onPublicEvent(activity('new-activity'), { source: 'run' })
    session.onPublicEvent(activity('other-run'), { source: 'attach', runId: 'active' })
    session.onPublicEvent(activity('local-reconnect'), { source: 'attach', runId: 'next' })
    expect([...session.getSnapshot().liveActivityIds]).toEqual(['new-activity', 'local-reconnect'])
    session.dispose()
  })

  it('restores current submission file versions discovered during stream recovery', async () => {
    const files = ['earlier-file', 'submitted-file'].map((id) => ({
      id,
      role: 'activity',
      activityType: 'moldy.file_event',
      content: { op: 'updated' },
    }))
    const result = snapshot({
      runId: 'submitted',
      selectedPhysicalRunId: physical,
      latestPhysicalRunId: physical,
      messages: files,
      messageLinks: files.map(({ id }) => ({
        messageId: id,
        uiMessageId: null,
        physicalRunId: id === 'submitted-file' ? physical : threadId,
      })),
    })
    const session = sessionFor(async () => result)
    await session.history.load()
    expect(session.getSnapshot().liveActivityIds.size).toBe(0)

    session.onRunAccepted({ runId: 'submitted', physicalRunId: physical })
    await session.refreshRepository()
    expect([...session.getSnapshot().liveActivityIds]).toEqual(['submitted-file'])
    session.dispose()
  })

  it('rejects a superseded response even when the transport delivers it after the new branch', async () => {
    const old = deferred<WireChatSnapshot>()
    const current = deferred<WireChatSnapshot>()
    const read = vi
      .fn<ReadSnapshot>()
      .mockReturnValueOnce(old.promise)
      .mockReturnValueOnce(current.promise)
    const session = sessionFor(read)
    const first = session.refreshRepository()
    const outdated = expect(first).rejects.toMatchObject({ name: 'AbortError' })
    const second = session.refreshRepository()
    const abortedDuringRefresh = read.mock.calls.map(([signal]) => signal?.aborted)
    current.resolve(snapshot({ activeRunId: 'new-branch', physicalRunId: physical }))
    await second
    old.resolve(snapshot({ activeRunId: 'old-branch', physicalRunId: physical }))
    await outdated
    expect(abortedDuringRefresh).toEqual([false, false])
    expect(session.getSnapshot().activeRunId).toBe('new-branch')
    session.dispose()
  })

  it('keeps the confirmed branch when a superseded GET later reports a denial', async () => {
    const stale = deferred<WireChatSnapshot>()
    const confirmed = snapshot({ activeRunId: 'confirmed', physicalRunId: physical })
    const read = vi
      .fn<ReadSnapshot>()
      .mockReturnValueOnce(stale.promise)
      .mockResolvedValueOnce(confirmed)
    const session = sessionFor(read)
    const first = session.refreshRepository()
    await session.refreshRepository()
    const state = session.getSnapshot()
    stale.reject(new ApiError(404, 'snapshot_unavailable', 'Unable to read history'))
    await expect(first).rejects.toBeDefined()
    expect(session.getSnapshot()).toBe(state)
    expect(state).toMatchObject({ readDenied: false, snapshot: confirmed })
    session.dispose()
  })

  it('still cancels the GET when its caller explicitly aborts', async () => {
    const pending = deferred<WireChatSnapshot>()
    const read = vi.fn<ReadSnapshot>().mockReturnValueOnce(pending.promise)
    const session = sessionFor(read)
    const caller = new AbortController()
    const result = session.refreshRepository({ signal: caller.signal })
    caller.abort()
    expect(read.mock.calls[0][0]?.aborted).toBe(true)
    pending.resolve(snapshot({ activeRunId: 'obsolete', physicalRunId: physical }))
    await expect(result).rejects.toMatchObject({ name: 'AbortError' })
    expect(session.getSnapshot()).toMatchObject({ snapshot: null, readDenied: false })
    session.dispose()
  })

  it.each(['access revocation', 'session disposal'] as const)(
    'aborts every outstanding snapshot GET on %s and discards buffered results',
    async (reason) => {
      const old = deferred<WireChatSnapshot>()
      const current = deferred<WireChatSnapshot>()
      const read = vi
        .fn<ReadSnapshot>()
        .mockReturnValueOnce(old.promise)
        .mockReturnValueOnce(current.promise)
      const session = sessionFor(read)
      const results = Promise.allSettled([session.refreshRepository(), session.refreshRepository()])
      expect(read.mock.calls.map(([signal]) => signal?.aborted)).toEqual([false, false])
      if (reason === 'access revocation') {
        session.onPublicEvent(
          { type: EventType.RUN_ERROR, code: 'AG_UI_READ_DENIED', threadId },
          { source: 'attach' },
        )
      } else {
        session.dispose()
      }
      expect(read.mock.calls.map(([signal]) => signal?.aborted)).toEqual([true, true])
      const cleared = session.getSnapshot()
      expect(cleared.snapshot).toBeNull()
      expect(cleared.readDenied).toBe(reason === 'access revocation')
      current.resolve(snapshot({ activeRunId: 'departed', physicalRunId: physical }))
      old.resolve(snapshot({ activeRunId: 'older', physicalRunId: physical }))
      expect(await results).toMatchObject([
        { status: 'rejected', reason: { name: 'AbortError' } },
        { status: 'rejected', reason: { name: 'AbortError' } },
      ])
      expect(session.getSnapshot()).toBe(cleared)
      session.dispose()
    },
  )

  it('never notifies a disposed conversation subscriber when an old GET finally returns', async () => {
    const waiting = deferred<WireChatSnapshot>()
    const session = sessionFor(() => waiting.promise)
    const changed = vi.fn()
    session.subscribe(changed)
    const read = session.refreshRepository()
    const disposed = expect(read).rejects.toMatchObject({ name: 'AbortError' })
    session.dispose()
    changed.mockClear()
    waiting.resolve(snapshot({ activeRunId: 'departed', physicalRunId: physical }))
    await disposed
    expect(changed).not.toHaveBeenCalled()
    expect(session.getSnapshot().activeRunId).toBeNull()
  })
})

it('keeps unfinished plan history but stops live progress at the run boundary', async () => {
  const todos = [{ id: '1', content: '이전 보고서 쓰기', status: 'in_progress' }]
  const session = sessionFor(async () => snapshot({ todos }))
  await session.history.load()
  expect(session.getSnapshot().deepAgentsState).toMatchObject({ todos, todosLive: false })
  const runId = 'new-chat-edit'
  session.onRunAccepted({ runId, physicalRunId: physical })
  expect(session.getSnapshot().deepAgentsState.todos).toEqual([])
  const context = { source: 'run' as const, runId }
  session.onPublicEvent({ type: EventType.STATE_SNAPSHOT, snapshot: { todos } }, context)
  expect(session.getSnapshot().deepAgentsState).toMatchObject({ todos, todosLive: true })
  session.onPublicEvent(
    { type: EventType.RUN_FINISHED, threadId, runId, outcome: { type: 'success' } },
    context,
  )
  expect(session.getSnapshot().deepAgentsState).toMatchObject({ todos, todosLive: false })
  session.dispose()
})
