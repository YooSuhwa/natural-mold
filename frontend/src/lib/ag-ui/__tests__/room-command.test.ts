import { runHttpRequest, transformHttpEventStream, verifyEvents } from '@ag-ui/client'
import { describe, expect, it } from 'vitest'
import { readRoomReceipt, roomCommandInput, type RoomCommand } from '../room-command'

const roomId = '148baebf-8532-4db8-ab53-af9fe60955a1'
const requestId = '974a0556-04c1-48b7-9e32-7de5bba9f333'
const receiptId = '516dd249-2510-4412-b733-1bc56b7eb390'
const messageId = '63c445e6-078b-4b45-8f7d-ef9738877353'

function receive(frames: readonly unknown[], operation: RoomCommand['operation'] = 'room_post') {
  const response = new Response(frames.map((e) => `data: ${JSON.stringify(e)}\n\n`).join(''), {
    headers: { 'Content-Type': 'text/event-stream' },
  })
  const events = transformHttpEventStream(runHttpRequest(async () => response)).pipe(verifyEvents())
  return readRoomReceipt(events, roomId, operation, requestId)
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
}
const acknowledgement = { type: 'CUSTOM', name: 'moldy.command_receipt', value: receipt }
const finished = { type: 'RUN_FINISHED', threadId: roomId, runId, outcome: { type: 'success' } }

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

  const versioned = { messageId, expectedVersion: 3 }
  const task = { taskId: roomId, expectedAssignmentId: null }
  const controls: RoomCommand[] = [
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

  it('rejects private attachment references and blank drafts before making the request', () => {
    const privateAttachment = { ...command, attachmentIds: [messageId] }
    expect(() => roomCommandInput(roomId, privateAttachment, requestId)).toThrow()
    expect(() => roomCommandInput(roomId, { ...command, text: '  ' }, requestId)).toThrow()
  })
})

describe('room command response', () => {
  it('accepts the completed transport receipt for the requested command', async () => {
    await expect(receive([opened, acknowledgement, finished])).resolves.toEqual(receipt)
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
        'room_publish',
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
