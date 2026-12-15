import { roomHandoff } from './room-handoff'
import type { RoomWaitAnswer } from './room-types'
import type { BaseEvent, RunAgentInput } from '@ag-ui/core'
import { lastValueFrom, take, timeout, toArray, type Observable } from 'rxjs'
import { z } from 'zod'
import {
  ROOM_FOLLOWUP_TEXT_LIMIT,
  ROOM_INSTRUCTION_FILE_LIMIT,
  ROOM_POST_LIMITS,
} from './room-command-limits'

const id = z.guid().toLowerCase()

function nonblankText(maxLength: number) {
  return z.string().refine((value) => value.trim().length > 0 && [...value].length <= maxLength)
}

const body = nonblankText(ROOM_POST_LIMITS.text)
const metadataVersion = z.int().min(0).max(2_147_483_646)
const revision = z.int().positive()
const versionedMessage = { messageId: id, expectedVersion: revision }
const recipient = z.strictObject({ kind: z.enum(['user', 'agent']), id })
function fileVersionIds(limit: number) {
  return z
    .array(id)
    .max(limit)
    .refine((ids) => new Set(ids).size === ids.length)
    .optional()
}

const commandSchema = z.discriminatedUnion('operation', [
  z
    .strictObject({
      operation: z.literal('room_post'),
      requestAgent: z.boolean().optional(),
      aggregateAgentId: id.optional(),
      builderReturnSessionId: id.optional(),
      text: body,
      recipientIds: z.array(recipient).max(ROOM_POST_LIMITS.recipients).optional(),
      replyToMessageId: id.nullable().optional(),
      audience: z.enum(['room', 'humans']).optional(),
      fileVersionIds: fileVersionIds(ROOM_POST_LIMITS.files),
      resultFileFormat: z.enum(['text', 'markdown']).nullable().optional(),
    })
    .refine(({ aggregateAgentId, recipientIds = [], audience }) => {
      if (!aggregateAgentId) return true
      const agents = recipientIds.filter((entry) => entry.kind === 'agent')
      return (
        audience !== 'humans' &&
        agents.length >= 2 &&
        agents.length <= 8 &&
        agents.some((entry) => entry.id === aggregateAgentId)
      )
    })
    .refine(
      (post) =>
        !post.requestAgent ||
        (!post.recipientIds?.length && !post.replyToMessageId && post.audience !== 'humans'),
    )
    .refine(
      ({ recipientIds = [] }) =>
        new Set(recipientIds.map(({ kind, id }) => `${kind}:${id}`)).size === recipientIds.length,
    )
    .refine(
      (post) =>
        !post.resultFileFormat ||
        post.recipientIds?.some((recipient) => recipient.kind === 'agent'),
    )
    .refine(
      (post) => post.audience !== 'humans' || !post.recipientIds?.some((r) => r.kind === 'agent'),
    ),
  z.strictObject({
    operation: z.literal('room_close_request'),
    taskId: id,
    decision: z.enum(['dismiss', 'cancel']),
  }),
  z.strictObject({ operation: z.literal('room_edit'), ...versionedMessage, text: body }),
  z.strictObject({ operation: z.literal('room_delete'), ...versionedMessage }),
  z.strictObject({
    operation: z.literal('room_hide'),
    ...versionedMessage,
    reason: z.enum(['personal_data', 'inappropriate', 'other']),
  }),
  z.strictObject({
    operation: z.literal('room_answer'),
    assignmentId: id,
    waitId: id,
    answerToken: z.string().regex(/^[0-9a-f]{64}$/),
    answer: z.discriminatedUnion('kind', [
      z.strictObject({ kind: z.literal('text'), text: body }),
      z.strictObject({ kind: z.literal('option'), optionIndex: z.int().min(0).max(31) }),
      z.strictObject({
        kind: z.literal('options'),
        optionIndices: z.array(z.int().min(0).max(31)).min(1).max(32)
          .refine((indices) => new Set(indices).size === indices.length),
      }),
      z.strictObject({
        kind: z.literal('connection'),
        action: z.enum(['retry', 'skip', 'cancel']),
        attempt: revision.max(2_147_483_647),
      }),
    ]),
  }),
  z.strictObject({
    operation: z.literal('room_followup'),
    assignmentId: id,
    text: nonblankText(ROOM_FOLLOWUP_TEXT_LIMIT),
  }),
  z.strictObject({ operation: z.literal('room_cancel'), assignmentId: id }),
  z.strictObject({
    operation: z.literal('room_retry'),
    assignmentId: id,
    messageId: id,
    expectedVersion: revision.max(2_147_483_647),
  }),
  z
    .strictObject({
      operation: z.literal('room_assign'),
      handoff: roomHandoff.optional(),
      planToken: z
        .string()
        .regex(/^[0-9a-f]{64}$/)
        .optional(),
      opinionPeerIds: z.array(id).min(1).max(7).optional(),
      taskId: id,
      expectedAssignmentId: id.nullable(),
      agentId: id,
    })
    .refine(({ opinionPeerIds, agentId, handoff, planToken, expectedAssignmentId }) =>
      !opinionPeerIds || (
        !handoff && !planToken && expectedAssignmentId === null &&
        new Set([agentId, ...opinionPeerIds]).size === opinionPeerIds.length + 1
      ),
    ),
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
    fileVersionIds: fileVersionIds(ROOM_INSTRUCTION_FILE_LIMIT),
    expectedVersion: metadataVersion,
  }),
])
export type RoomCommand = z.input<typeof commandSchema>

export type RoomAnswerDecision = Extract<RoomCommand, { operation: 'room_answer' }>['answer']

export function canWriteRoomAnswer(slot: RoomWaitAnswer): boolean {
  return slot.kind === 'text' || slot.kind === 'options' ||
    (slot.kind === 'option' && slot.allowsCustomText === true)
}

export function roomQuestionDecision(
  slot: RoomWaitAnswer | undefined,
  draft: string,
  selected: readonly number[],
): RoomAnswerDecision | null {
  if (!slot || slot.kind === 'connection') return null
  const text = draft.trim()
  if (text) {
    return canWriteRoomAnswer(slot) && [...text].length <= ROOM_POST_LIMITS.text
      ? { kind: 'text', text }
      : null
  }
  if (slot.kind === 'text' || !selected.every((index) => slot.options.some((choice) => choice.index === index))) {
    return null
  }
  if (slot.kind === 'option') {
    return selected.length === 1 ? { kind: 'option', optionIndex: selected[0] } : null
  }
  return selected.length >= slot.minSelections && selected.length <= slot.maxSelections
    ? { kind: 'options', optionIndices: [...selected].sort((a, b) => a - b) }
    : null
}

export function pickRoomChoice(selected: readonly number[], index: number, multiple: boolean): number[] {
  if (!multiple) return [index]
  return selected.includes(index) ? selected.filter((value) => value !== index) : [...selected, index]
}

function commandRunId(operation: RoomCommand['operation'], requestId: string): string {
  return `mctl1:${operation}:${requestId}`
}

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

const commonReceipt = { clientRequestId: id, receiptId: id, status: z.literal('accepted') }
const taskReferences = { requestId: id, taskId: id, assignmentId: id }
const workStatus = z.enum([
  'applied',
  'proposed',
  'rejected',
  'stopping',
  'result_unknown',
  'held',
  'waiting',
])
const answerReceipt = z.strictObject({
  ...commonReceipt,
  operation: z.literal('room_answer'),
  ...taskReferences,
  waitId: id,
})
const followupReceipt = z.strictObject({
  ...commonReceipt,
  operation: z.literal('room_followup'),
  ...taskReferences,
  workStatus: z.enum(['waiting', 'held', 'applied']),
})
const receiptSchema = z.strictObject({
  ...commonReceipt,
  operation: z.string(),
  messageId: id.optional(),
  messageVersion: revision.optional(),
  threadId: id.optional(),
  requestId: id.optional(),
  resultId: id.optional(),
  assignmentIds: z.array(id).optional(),
  taskId: id.optional(),
  assignmentId: id.optional(),
  proposalId: id.optional(),
  workStatus: workStatus.optional(),
  version: revision.optional(),
})
export type RoomCommandReceipt = z.output<typeof receiptSchema> & {
  operation: RoomCommand['operation']
  waitId?: string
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
    value: z.unknown(),
  }),
  z.strictObject({
    type: z.literal('RUN_FINISHED'),
    ...boundary,
    outcome: z.strictObject({ type: z.literal('success') }),
  }),
])

function matchesRotation(receipt: RoomCommandReceipt, originalId: string | null): boolean {
  if (!receipt.workStatus) return false
  const original = originalId?.toLowerCase()
  return receipt.workStatus === 'applied'
    ? receipt.assignmentId !== undefined && receipt.assignmentId !== original
    : receipt.assignmentId === original
}

function matchesTarget(command: RoomCommand, receipt: RoomCommandReceipt): boolean {
  switch (command.operation) {
    case 'room_edit':
    case 'room_delete':
    case 'room_hide':
      return (
        receipt.messageId === command.messageId.toLowerCase() &&
        receipt.messageVersion === command.expectedVersion + 1 &&
        receipt.threadId !== undefined
      )
    case 'room_post': {
      const agents =
        command.recipientIds?.filter((recipient) => recipient.kind === 'agent').length ?? 0
      const assignments = receipt.assignmentIds
      const correctTargets = command.aggregateAgentId
        ? agents >= 2 &&
          command.recipientIds?.some(
            (p) => p.kind === 'agent' && p.id === command.aggregateAgentId,
          ) === true &&
          receipt.requestId !== undefined &&
          receipt.taskId !== undefined &&
          assignments === undefined
        : command.requestAgent
          ? receipt.requestId !== undefined &&
            receipt.taskId !== undefined &&
            assignments === undefined
          : agents === 0
            ? receipt.requestId === undefined &&
              receipt.taskId === undefined &&
              assignments === undefined
            : receipt.requestId !== undefined &&
              assignments?.length === agents &&
              new Set(assignments).size === agents
      return (
        correctTargets &&
        receipt.messageVersion === 1 &&
        receipt.messageId !== undefined &&
        receipt.threadId !== undefined &&
        (Boolean(command.replyToMessageId) || receipt.threadId === receipt.messageId)
      )
    }
    case 'room_metadata':
    case 'room_instructions':
      return receipt.version === command.expectedVersion + 1
    case 'room_publish':
      return (
        receipt.assignmentId === command.assignmentId.toLowerCase() &&
        receipt.resultId === command.resultId.toLowerCase() &&
        receipt.requestId !== undefined &&
        receipt.threadId !== undefined
      )
    case 'room_answer':
      return (
        receipt.waitId === command.waitId.toLowerCase() &&
        receipt.assignmentId === command.assignmentId.toLowerCase()
      )
    case 'room_followup':
      return matchesRotation(receipt, command.assignmentId)
    case 'room_close_request':
      return (
        receipt.taskId === command.taskId.toLowerCase() &&
        receipt.requestId !== undefined &&
        !receipt.assignmentId
      )
    case 'room_cancel':
      return (
        receipt.taskId !== undefined &&
        receipt.workStatus !== undefined &&
        receipt.assignmentId === command.assignmentId.toLowerCase()
      )
    case 'room_retry':
      return receipt.taskId !== undefined && matchesRotation(receipt, command.assignmentId)
    case 'room_confirm':
      if (receipt.taskId !== command.taskId.toLowerCase()) return false
      if (command.decision === 'failure')
        return (
          receipt.workStatus === 'applied' &&
          receipt.assignmentId === command.expectedAssignmentId.toLowerCase()
        )
      return matchesRotation(receipt, command.expectedAssignmentId)
    case 'room_assign':
      return (
        receipt.taskId === command.taskId.toLowerCase() &&
        (receipt.workStatus !== 'proposed' || receipt.proposalId !== undefined) &&
        matchesRotation(receipt, command.expectedAssignmentId)
      )
    case 'room_decide_assignment':
      return (
        receipt.taskId === command.taskId.toLowerCase() &&
        receipt.proposalId === command.proposalId.toLowerCase() &&
        (command.decision === 'reject') === (receipt.workStatus === 'rejected') &&
        matchesRotation(receipt, command.expectedAssignmentId)
      )
  }
}

/** The source has passed the SDK's verifyEvents. Correlate the room-specific acknowledgement. */
export async function readRoomReceipt(
  events: Observable<BaseEvent>,
  roomId: string,
  command: RoomCommand,
  clientRequestId: string,
): Promise<RoomCommandReceipt> {
  const operation = command.operation
  const requestId = id.parse(clientRequestId)
  const threadId = id.parse(roomId)
  const runId = commandRunId(operation, requestId)
  const frames = await lastValueFrom(events.pipe(timeout({ each: 15_000 }), take(4), toArray()))
  const parsed = acknowledgement.safeParse(frames)
  if (!parsed.success) throw new Error('Invalid room command acknowledgement.')
  const [open, { value }, finish] = parsed.data
  const schema =
    operation === 'room_answer'
      ? answerReceipt
      : operation === 'room_followup'
        ? followupReceipt
        : receiptSchema
  const checked = schema.safeParse(value)
  if (!checked.success) throw new Error('Invalid room command receipt.')
  const receipt = checked.data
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
  const accepted: RoomCommandReceipt = { ...receipt, operation }
  if (!matchesTarget(command, accepted))
    throw new Error('Room command acknowledged an unexpected target or revision.')
  return accepted
}
