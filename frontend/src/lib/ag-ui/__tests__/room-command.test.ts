import { runHttpRequest, transformHttpEventStream, verifyEvents } from '@ag-ui/client'
import { describe, expect, it } from 'vitest'
import { readRoomReceipt, roomCommandInput, type RoomCommand } from '../room-command'

const roomId = '148baebf-8532-4db8-ab53-af9fe60955a1'
const requestId = '974a0556-04c1-48b7-9e32-7de5bba9f333'
const receiptId = '516dd249-2510-4412-b733-1bc56b7eb390'
const messageId = '63c445e6-078b-4b45-8f7d-ef9738877353'

function receive(frames: readonly unknown[], expected: RoomCommand = command) {
  const response = new Response(frames.map((e) => `data: ${JSON.stringify(e)}\n\n`).join(''), {
    headers: { 'Content-Type': 'text/event-stream' },
  })
  const events = transformHttpEventStream(runHttpRequest(async () => response)).pipe(verifyEvents())
  return readRoomReceipt(events, roomId, expected, requestId)
}

const command = {
  operation: 'room_post',
  text: 'Hello!',
  audience: 'room',
} satisfies RoomCommand
const runId = `mctl1:room_post:${requestId}`
const opened = { type: 'RUN_STARTED', threadId: roomId, runId, protocolVersion: '1.0' }
const receipt = {
  status: 'accepted',
  operation: 'room_post',
  clientRequestId: requestId,
  receiptId,
  messageId,
  messageVersion: 1,
  threadId: messageId,
}
const acknowledgement = { type: 'CUSTOM', name: 'moldy.command_receipt', value: receipt }
const finished = { type: 'RUN_FINISHED', threadId: roomId, runId, outcome: { type: 'success' } }

const answer = {
  operation: 'room_answer',
  assignmentId: requestId,
  waitId: messageId,
  answerToken: 'ad'.repeat(32),
  answer: { kind: 'text', text: 'checked' },
} satisfies RoomCommand
const followup = {
  operation: 'room_followup',
  assignmentId: requestId,
  text: 'update',
} satisfies RoomCommand

describe('room command envelope', () => {
  it('carries text only in the strict versioned command and preserves its retry identity', () => {
    const input = roomCommandInput(roomId, command, requestId)
    expect(input).toEqual({
      threadId: roomId,
      runId,
      protocolVersion: '1.0',
      state: {},
      messages: [],
      tools: [],
      context: [],
      forwardedProps: { moldy: { ...command, clientRequestId: requestId } },
    })
    expect(roomCommandInput(roomId.toUpperCase(), command, requestId.toUpperCase())).toEqual(input)
  })

  it('uses structured recipients and immutable file versions independently of text', () => {
    const user = { kind: 'user', id: receiptId } as const
    const agent = { kind: 'agent', id: messageId } as const
    const post = {
      ...command,
      text: '@human',
      recipientIds: [agent, user],
      replyToMessageId: requestId,
      fileVersionIds: [receiptId],
    }
    expect(roomCommandInput(roomId, post, requestId).forwardedProps).toEqual({
      moldy: { ...post, clientRequestId: requestId },
    })
    expect(
      roomCommandInput(roomId, { ...post, resultFileFormat: 'markdown' }, requestId).forwardedProps,
    ).toEqual({ moldy: { ...post, resultFileFormat: 'markdown', clientRequestId: requestId } })
    expect(() =>
      roomCommandInput(roomId, { ...command, resultFileFormat: 'text' }, requestId),
    ).toThrow()
    expect(() => roomCommandInput(roomId, { ...post, audience: 'humans' }, requestId)).toThrow()
    expect(() =>
      roomCommandInput(roomId, { ...post, recipientIds: [user, user] }, requestId),
    ).toThrow()
    expect(() =>
      roomCommandInput(roomId, { ...post, fileVersionIds: [receiptId, receiptId] }, requestId),
    ).toThrow()
  })

  it('pins an edited retry to the assignment and message revision, and a publication to its result', () => {
    const retry = {
      operation: 'room_retry',
      assignmentId: receiptId,
      messageId,
      expectedVersion: 2,
    } satisfies RoomCommand
    expect(roomCommandInput(roomId, retry, requestId).forwardedProps).toEqual({
      moldy: { ...retry, clientRequestId: requestId },
    })
    expect(() => roomCommandInput(roomId, { ...retry, expectedVersion: 0 }, requestId)).toThrow()
    const callerSuppliedOutput = {
      operation: 'room_publish',
      resultId: receiptId,
      assignmentId: roomId,
      expectedVersion: 1,
      text: 'output',
    } as const
    expect(() => roomCommandInput(roomId, callerSuppliedOutput, requestId)).toThrow()
  })

  it('uses the server’s Unicode length and initial revision for protected metadata', () => {
    const name = {
      operation: 'room_metadata',
      field: 'name',
      text: '🐈'.repeat(200),
      expectedVersion: 0,
    } satisfies RoomCommand
    expect(roomCommandInput(roomId, name, requestId).forwardedProps).toEqual({
      moldy: { ...name, clientRequestId: requestId },
    })
    expect(() => roomCommandInput(roomId, { ...name, text: name.text + '🐈' }, requestId)).toThrow()
  })

  it('keeps inherited instruction files distinct from clearing or replacing them', () => {
    const instruction = {
      operation: 'room_instructions',
      text: 'read references',
      expectedVersion: 2,
    } satisfies RoomCommand
    const payload = (ids?: string[]) =>
      roomCommandInput(
        roomId,
        ids === undefined ? instruction : { ...instruction, fileVersionIds: ids },
        requestId,
      ).forwardedProps
    expect(payload()).toEqual({ moldy: { ...instruction, clientRequestId: requestId } })
    expect(payload([])).toEqual({
      moldy: { ...instruction, clientRequestId: requestId, fileVersionIds: [] },
    })
    const ids = Array.from(
      { length: 16 },
      (_, i) => `aaaaaaaa-0000-4000-a000-${i.toString(16).padStart(12, '0')}`,
    )
    expect(payload(ids)).toEqual({
      moldy: { ...instruction, clientRequestId: requestId, fileVersionIds: ids },
    })
    expect(() => payload([...ids, messageId])).toThrow()
    expect(() => payload([messageId, messageId.toUpperCase()])).toThrow()
    expect(() => payload(['not-a-uuid'])).toThrow()
  })

  const versioned = { messageId, expectedVersion: 3 }
  const task = { taskId: roomId, expectedAssignmentId: null }
  const controls: RoomCommand[] = [
    answer,
    { ...answer, answer: { kind: 'option', optionIndex: 2 } },
    { ...answer, answer: { kind: 'connection', action: 'skip', attempt: 3 } },
    followup,
    { operation: 'room_edit', ...versioned, text: 'edited' },
    { operation: 'room_delete', ...versioned },
    { operation: 'room_hide', ...versioned, reason: 'personal_data' },
    { operation: 'room_cancel', assignmentId: receiptId },
    { operation: 'room_assign', ...task, agentId: messageId },
    { operation: 'room_confirm', ...task, expectedAssignmentId: messageId, decision: 'failure' },
    { operation: 'room_decide_assignment', ...task, proposalId: requestId, decision: 'accept' },
    { operation: 'room_publish', resultId: requestId, assignmentId: roomId, expectedVersion: 1 },
    { operation: 'room_instructions', text: 'instructions', expectedVersion: 0 },
  ]
  it.each(controls)('binds $operation to its original request and target', (control) => {
    const input = roomCommandInput(roomId, control, requestId)
    expect(input.runId).toBe(`mctl1:${control.operation}:${requestId}`)
    expect(input.forwardedProps).toEqual({ moldy: { ...control, clientRequestId: requestId } })
  })

  it('rejects stale or malformed question handles and out-of-bounds answers before sending', () => {
    expect(() =>
      roomCommandInput(
        roomId,
        { ...answer, answerToken: answer.answerToken.toUpperCase() },
        requestId,
      ),
    ).toThrow()
    expect(() =>
      roomCommandInput(
        roomId,
        { ...answer, answer: { kind: 'option', optionIndex: 32 } },
        requestId,
      ),
    ).toThrow()
    expect(() =>
      roomCommandInput(
        roomId,
        { ...answer, answer: { kind: 'connection', action: 'retry', attempt: 0 } },
        requestId,
      ),
    ).toThrow()
    expect(() =>
      roomCommandInput(roomId, { ...followup, text: '🐈'.repeat(16_001) }, requestId),
    ).toThrow()
  })

  it('rejects private attachment references and blank drafts before making the request', () => {
    const privateAttachment = { ...command, attachmentIds: [messageId] }
    expect(() => roomCommandInput(roomId, privateAttachment, requestId)).toThrow()
    expect(() => roomCommandInput(roomId, { ...command, text: '  ' }, requestId)).toThrow()
  })
})

describe('room command response', () => {
  function readTarget(expected: RoomCommand, fields: object) {
    const runId = `mctl1:${expected.operation}:${requestId}`
    const value = {
      operation: expected.operation,
      clientRequestId: requestId,
      receiptId,
      status: 'accepted',
      ...fields,
    }
    return receive(
      [
        { ...opened, runId },
        { ...acknowledgement, value },
        { ...finished, runId },
      ],
      expected,
    )
  }

  const amended = { messageId, expectedVersion: 3 }
  const messageChanges: RoomCommand[] = [
    { operation: 'room_edit', ...amended, text: 'updated' },
    { operation: 'room_delete', ...amended },
    { operation: 'room_hide', ...amended, reason: 'other' },
  ]
  it.each(messageChanges)(
    'checks the immutable $operation receipt against the submitted revision even on retry',
    async (expected) => {
      const right = { messageId, threadId: roomId, messageVersion: 4 }
      const first = await readTarget(expected, right)
      await expect(readTarget(expected, right)).resolves.toEqual(first)
      for (const changed of [
        { messageId: roomId },
        { messageVersion: 3 },
        { messageVersion: 5 },
        { messageId: undefined },
        { messageVersion: undefined },
      ]) {
        await expect(readTarget(expected, { ...right, ...changed })).rejects.toThrow()
      }
    },
  )

  it('acknowledges one unique assignment per directly addressed agent and none for a human post', async () => {
    const post = {
      ...command,
      recipientIds: [
        { kind: 'agent', id: roomId },
        { kind: 'agent', id: receiptId },
      ],
    } satisfies RoomCommand
    const publicMessage = { messageId, threadId: messageId, messageVersion: 1 }
    const fanout = { ...publicMessage, requestId, assignmentIds: [roomId, receiptId] }
    await expect(readTarget(post, fanout)).resolves.toMatchObject(fanout)
    await expect(readTarget(post, publicMessage)).rejects.toThrow()
    await expect(readTarget(post, { ...fanout, assignmentIds: [roomId, roomId] })).rejects.toThrow()
    await expect(readTarget(command, fanout)).rejects.toThrow()
    await expect(readTarget(command, { ...publicMessage, threadId: roomId })).rejects.toThrow()
    await expect(
      readTarget(
        { ...command, replyToMessageId: receiptId },
        { ...publicMessage, threadId: roomId },
      ),
    ).resolves.toMatchObject({ threadId: roomId })
  })

  it('checks explicit cancel and keeps pending retry bound to its predecessor', async () => {
    const cancel = { operation: 'room_cancel', assignmentId: messageId } satisfies RoomCommand
    const retry = {
      operation: 'room_retry',
      assignmentId: messageId,
      ...amended,
    } satisfies RoomCommand
    const pending = { taskId: receiptId, assignmentId: messageId, workStatus: 'waiting' }
    await expect(readTarget(cancel, { ...pending, workStatus: 'applied' })).resolves.toMatchObject({
      assignmentId: messageId,
    })
    await expect(readTarget(cancel, { ...pending, assignmentId: roomId })).rejects.toThrow()
    await expect(readTarget(retry, pending)).resolves.toMatchObject({ assignmentId: messageId })
    await expect(readTarget(retry, { ...pending, assignmentId: roomId })).rejects.toThrow()
    await expect(readTarget(retry, { ...pending, workStatus: 'applied' })).rejects.toThrow()
    await expect(
      readTarget(retry, { ...pending, workStatus: 'applied', assignmentId: roomId }),
    ).resolves.toMatchObject({ assignmentId: roomId })
  })

  it('checks settings revisions, unassigned proposals and the exact rejection being decided', async () => {
    const settings = {
      operation: 'room_instructions',
      expectedVersion: 4,
      text: 'new',
    } satisfies RoomCommand
    await expect(readTarget(settings, { version: 5 })).resolves.toMatchObject({ version: 5 })
    await expect(readTarget(settings, { version: 4 })).rejects.toThrow()
    const target = { taskId: roomId, expectedAssignmentId: null }
    const assign = { operation: 'room_assign', ...target, agentId: messageId } satisfies RoomCommand
    const proposed = { taskId: roomId, workStatus: 'proposed', proposalId: requestId }
    await expect(readTarget(assign, proposed)).resolves.toMatchObject(proposed)
    await expect(readTarget(assign, { ...proposed, taskId: messageId })).rejects.toThrow()
    const decide = {
      operation: 'room_decide_assignment',
      ...target,
      proposalId: requestId,
      decision: 'reject',
    } satisfies RoomCommand
    await expect(
      readTarget(decide, { ...proposed, workStatus: 'rejected' }),
    ).resolves.toMatchObject({ proposalId: requestId })
    await expect(
      readTarget(decide, { ...proposed, workStatus: 'rejected', proposalId: receiptId }),
    ).rejects.toThrow()
  })

  it('accepts the completed transport receipt for the requested command', async () => {
    await expect(receive([opened, acknowledgement, finished])).resolves.toEqual(receipt)
  })

  it('correlates the exact answer wait and assignment and decodes only permitted fields', async () => {
    const runId = `mctl1:room_answer:${requestId}`
    const make = (value: object) => [
      { ...opened, runId },
      { ...acknowledgement, value },
      { ...finished, runId },
    ]
    const result = {
      operation: 'room_answer',
      clientRequestId: requestId,
      status: 'accepted',
      receiptId,
      assignmentId: answer.assignmentId,
      requestId: roomId,
      taskId: receiptId,
      waitId: answer.waitId,
    }
    await expect(receive(make(result), answer)).resolves.toEqual(result)
    for (const changed of [
      { waitId: roomId },
      { assignmentId: roomId },
      { waitId: undefined },
      { answer: 'unchecked' },
      { workStatus: 'held' },
    ]) {
      await expect(receive(make({ ...result, ...changed }), answer)).rejects.toThrow()
    }
  })

  it('accepts a followup routed to the next attempt and rejects incomplete receipts or echoed input', async () => {
    const runId = `mctl1:room_followup:${requestId}`
    const make = (value: object) => [
      { ...opened, runId },
      { ...acknowledgement, value },
      { ...finished, runId },
    ]
    const result = {
      operation: 'room_followup',
      clientRequestId: requestId,
      status: 'accepted',
      receiptId,
      requestId: roomId,
      taskId: receiptId,
      assignmentId: messageId,
      workStatus: 'applied',
    }
    await expect(receive(make(result), followup)).resolves.toEqual(result)
    for (const changed of [
      { assignmentId: undefined },
      { workStatus: undefined },
      { workStatus: 'proposed' },
      { assignmentId: followup.assignmentId },
      { workStatus: 'held' },
      { waitId: messageId },
      { text: 'unchecked' },
    ]) {
      await expect(receive(make({ ...result, ...changed }), followup)).rejects.toThrow()
    }
  })

  it('accepts the projected result references returned by room_publish', async () => {
    const publishRun = `mctl1:room_publish:${requestId}`
    const result = {
      operation: 'room_publish',
      clientRequestId: requestId,
      receiptId,
      status: 'accepted',
      resultId: messageId,
      requestId: receiptId,
      assignmentId: requestId,
      threadId: roomId,
    }
    await expect(
      receive(
        [
          { ...opened, runId: publishRun },
          { ...acknowledgement, value: result },
          { ...finished, runId: publishRun },
        ],
        {
          operation: 'room_publish',
          assignmentId: requestId,
          resultId: messageId,
          expectedVersion: 1,
        },
      ),
    ).resolves.toEqual(result)
  })

  it.each([
    ['missing acknowledgement', [opened, finished]],
    ['missing finish', [opened, acknowledgement]],
    ['request echo', [{ ...opened, rawEvent: { text: 'unpublished' } }, acknowledgement, finished]],
    ['old run version', [{ ...opened, protocolVersion: '0.0.57' }, acknowledgement, finished]],
    ['different room', [opened, acknowledgement, { ...finished, threadId: messageId }]],
    ['different run', [opened, acknowledgement, { ...finished, runId: receiptId }]],
    [
      'non-success run',
      [opened, acknowledgement, { ...finished, outcome: { type: 'interrupt', interrupts: [] } }],
    ],
    ['unexpected event name', [opened, { ...acknowledgement, name: 'other' }, finished]],
    [
      'foreign command',
      [opened, { ...acknowledgement, value: { ...receipt, clientRequestId: messageId } }, finished],
    ],
    [
      'foreign operation',
      [opened, { ...acknowledgement, value: { ...receipt, operation: 'room_delete' } }, finished],
    ],
    [
      'unaccepted receipt',
      [opened, { ...acknowledgement, value: { ...receipt, status: 'proposed' } }, finished],
    ],
    [
      'unknown command fields',
      [opened, { ...acknowledgement, value: { ...receipt, sourceText: 'private' } }, finished],
    ],
    ['second receipt', [opened, acknowledgement, acknowledgement, finished]],
    ['extra run', [opened, acknowledgement, finished, opened]],
  ] as const)('rejects %s', async (_case, frames) => {
    await expect(receive(frames)).rejects.toThrow()
  })
})
