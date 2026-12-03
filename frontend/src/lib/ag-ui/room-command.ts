import type { BaseEvent, RunAgentInput } from '@ag-ui/core'
import { lastValueFrom, take, timeout, toArray, type Observable } from 'rxjs'
import { z } from 'zod'
import { ROOM_POST_LIMITS } from './room-command-limits'

const id = z.guid().toLowerCase()

// The API counts Unicode code points, including supplementary characters, as one each.
function nonblankText(maxLength: number) {
  return z.string().refine((value) => value.trim().length > 0 && [...value].length <= maxLength)
}

const body = nonblankText(ROOM_POST_LIMITS.text)
const metadataVersion = z.int().min(0).max(2_147_483_646)
const revision = z.int().positive()
const versionedMessage = { messageId: id, expectedVersion: revision }
const recipient = z.strictObject({ kind: z.enum(['user', 'agent']), id })
const commandSchema = z.discriminatedUnion('operation', [
  z
    .strictObject({
      operation: z.literal('room_post'),
      text: body,
      recipientIds: z.array(recipient).max(ROOM_POST_LIMITS.recipients).optional(),
      replyToMessageId: id.nullable().optional(),
      audience: z.enum(['room', 'humans']).optional(),
      fileVersionIds: z.array(id).max(ROOM_POST_LIMITS.files).optional(),
      resultFileFormat: z.enum(['text', 'markdown']).nullable().optional(),
    })
    .refine(
      ({ recipientIds = [] }) =>
        new Set(recipientIds.map(({ kind, id }) => `${kind}:${id}`)).size === recipientIds.length,
    )
    .refine(({ fileVersionIds = [] }) => new Set(fileVersionIds).size === fileVersionIds.length)
    .refine(
      (post) =>
        !post.resultFileFormat ||
        post.recipientIds?.some((recipient) => recipient.kind === 'agent'),
    )
    .refine(
      (post) => post.audience !== 'humans' || !post.recipientIds?.some((r) => r.kind === 'agent'),
    ),
  z.strictObject({ operation: z.literal('room_edit'), ...versionedMessage, text: body }),
  z.strictObject({ operation: z.literal('room_delete'), ...versionedMessage }),
  z.strictObject({
    operation: z.literal('room_hide'),
    ...versionedMessage,
    reason: z.enum(['personal_data', 'inappropriate', 'other']),
  }),
  z.strictObject({ operation: z.literal('room_cancel'), assignmentId: id }),
  z.strictObject({
    operation: z.literal('room_retry'),
    assignmentId: id,
    messageId: id,
    expectedVersion: revision.max(2_147_483_647),
  }),
  z.strictObject({
    operation: z.literal('room_assign'),
    taskId: id,
    expectedAssignmentId: id.nullable(),
    agentId: id,
  }),
  z.strictObject({
    operation: z.literal('room_confirm'),
    taskId: id,
    expectedAssignmentId: id,
    decision: z.enum(['retry', 'failure']),
  }),
  z.strictObject({
    operation: z.literal('room_decide_assignment'),
    taskId: id,
    expectedAssignmentId: id.nullable(),
    proposalId: id,
    decision: z.enum(['accept', 'reject']),
  }),
  z.strictObject({
    operation: z.literal('room_publish'),
    assignmentId: id,
    resultId: id,
    expectedVersion: revision,
  }),
  z
    .strictObject({
      operation: z.literal('room_metadata'),
      field: z.enum(['name', 'purpose']),
      text: nonblankText(2_000),
      expectedVersion: metadataVersion,
    })
    .refine((command) => command.field !== 'name' || [...command.text].length <= 200),
  z.strictObject({
    operation: z.literal('room_instructions'),
    text: nonblankText(16_000),
    expectedVersion: metadataVersion,
  }),
])
export type RoomCommand = z.input<typeof commandSchema>

function commandRunId(operation: RoomCommand['operation'], requestId: string): string {
  return `mctl1:${operation}:${requestId}`
}

/** Only the structured command, never local conversation history, is submitted. */
export function roomCommandInput(
  roomId: string,
  command: RoomCommand,
  clientRequestId: string,
): RunAgentInput {
  const requestId = id.parse(clientRequestId)
  const payload = commandSchema.parse(command)
  return {
    threadId: id.parse(roomId),
    runId: commandRunId(payload.operation, requestId),
    protocolVersion: '1.0',
    messages: [],
    tools: [],
    context: [],
    state: {},
    forwardedProps: { moldy: { ...payload, clientRequestId: requestId } },
  }
}

const receiptSchema = z.strictObject({
  operation: z.string(),
  clientRequestId: id,
  receiptId: id,
  status: z.literal('accepted'),
  messageId: id.optional(),
  messageVersion: revision.optional(),
  threadId: id.optional(),
  requestId: id.optional(),
  resultId: id.optional(),
  assignmentIds: z.array(id).optional(),
  taskId: id.optional(),
  assignmentId: id.optional(),
  proposalId: id.optional(),
  workStatus: z
    .enum(['applied', 'proposed', 'rejected', 'stopping', 'result_unknown', 'held', 'waiting'])
    .optional(),
  version: revision.optional(),
})
export type RoomCommandReceipt = z.output<typeof receiptSchema> & {
  operation: RoomCommand['operation']
}
const boundary = { threadId: id, runId: z.string(), timestamp: z.int().optional() }
const acknowledgement = z.tuple([
  z.strictObject({
    type: z.literal('RUN_STARTED'),
    ...boundary,
    protocolVersion: z.literal('1.0'),
  }),
  z.strictObject({
    type: z.literal('CUSTOM'),
    name: z.literal('moldy.command_receipt'),
    timestamp: z.int().optional(),
    value: receiptSchema,
  }),
  z.strictObject({
    type: z.literal('RUN_FINISHED'),
    ...boundary,
    outcome: z.strictObject({ type: z.literal('success') }),
  }),
])

/** The source has passed the SDK's verifyEvents. Correlate the room-specific acknowledgement. */
export async function readRoomReceipt(
  events: Observable<BaseEvent>,
  roomId: string,
  operation: RoomCommand['operation'],
  clientRequestId: string,
): Promise<RoomCommandReceipt> {
  const requestId = id.parse(clientRequestId)
  const threadId = id.parse(roomId)
  const runId = commandRunId(operation, requestId)
  const frames = await lastValueFrom(events.pipe(timeout({ each: 15_000 }), take(4), toArray()))
  const parsed = acknowledgement.safeParse(frames)
  if (!parsed.success) throw new Error('Invalid room command acknowledgement.')
  const [open, { value: receipt }, finish] = parsed.data
  if (
    open.threadId !== threadId ||
    finish.threadId !== threadId ||
    open.runId !== runId ||
    finish.runId !== runId ||
    receipt.clientRequestId !== requestId ||
    receipt.operation !== operation
  ) {
    throw new Error('Room command acknowledgement belongs to another request.')
  }
  return { ...receipt, operation }
}
