import { roomHandoff } from './room-handoff'
import { z } from 'zod'

export type { RoomCommand, RoomCommandReceipt } from './room-command'

export class RoomSnapshotRequired extends Error {}
export class RoomServerSnapshotRequired extends RoomSnapshotRequired {}

const id = z.guid()
const version = z.number().int().positive().max(Number.MAX_SAFE_INTEGER)
function optional<T extends z.ZodType>(schema: T) {
  return schema
    .nullable()
    .transform((value) => value ?? undefined)
    .optional()
}
const optionalLabel = optional(z.string().min(1))
const identityFields = {
  avatarRef: optionalLabel,
  avatarInitials: optionalLabel,
  avatarColor: optional(z.enum(['mint', 'sky', 'violet', 'amber', 'rose', 'slate'])),
  roleLabel: optionalLabel,
  ownerDisplayName: optionalLabel,
  publicSuffix: optionalLabel,
}

const author = z
  .strictObject({
    v: z.literal(1),
    kind: z.enum(['user', 'agent', 'system', 'anonymous', 'unverified']),
    id: optional(id),
    displayName: optionalLabel,
    currentDisplayName: optionalLabel,
    ...identityFields,
    isSelf: z.boolean(),
  })
  .refine((value) => {
    if (value.kind === 'user' || value.kind === 'agent') {
      return Boolean(value.id && value.displayName) && (!value.isSelf || value.kind === 'user')
    }
    return (
      !value.isSelf &&
      Object.entries(value).every(
        ([key, field]) => ['v', 'kind', 'isSelf'].includes(key) || field === undefined,
      )
    )
  })

const participant = z
  .strictObject({
    v: z.literal(1),
    kind: z.enum(['user', 'agent']),
    id,
    displayName: z.string().min(1),
    currentDisplayName: optionalLabel,
    ...identityFields,
    isSelf: z.boolean(),
    isTeamLead: optional(z.boolean()),
    canMention: z.boolean(),
    canRequest: z.boolean(),
    description: optional(
      z
        .string()
        .min(1)
        .refine((value) => [...value].length <= 160 && !/[\r\n\u2028\u2029]/u.test(value)),
    ),
  })
  .refine((value) => value.description === undefined || value.kind === 'agent')

export const roomMessage = z
  .strictObject({
    id,
    threadId: id,
    assignmentId: id.nullish(),
    replyToId: id.nullish().transform((value) => value ?? null),
    version,
    state: z.enum(['posted', 'edited', 'deleted', 'hidden']),
    createdAt: z.iso.datetime({ offset: true }),
    body: z
      .string()
      .nullish()
      .transform((value) => value ?? null),
    author,
    mentions: z.array(author.refine((value) => value.kind === 'user' || value.kind === 'agent')),
    automationKind: z.enum(['schedule', 'webhook']).optional(),
    workRequest: z.literal(true).optional(),
    canEdit: z.boolean(),
    canDelete: z.boolean(),
    canHide: z.boolean(),
  })
  .refine(
    (value) =>
      value.state === 'posted' ||
      value.state === 'edited' ||
      (value.body === null && value.mentions.length === 0 && value.workRequest === undefined),
  )

export const roomPeerExchange = z.strictObject({
  id,
  recipient: author,
  askedAt: optional(z.iso.datetime({ offset: true })),
  repliedAt: optional(z.iso.datetime({ offset: true })),
  replied: z.boolean(),
  late: optional(z.boolean()),
  question: optional(z.string()),
  reply: optional(z.string()),
  detailAssignmentId: optional(id),
})

export const roomAssignment = z.strictObject({
  id,
  requestId: id,
  messageId: id,
  taskId: id,
  attemptNo: version,
  version,
  status: z.enum(['queued', 'running', 'waiting', 'completed', 'failed', 'canceled', 'rejected']),
  waitReason: z
    .string()
    .nullish()
    .transform((value) => value ?? null),
  assignee: author,
  peerExchanges: optional(z.array(roomPeerExchange)),
  detailAllowed: z.boolean(),
  canCancel: z.boolean(),
  canPublish: z.boolean(),
  canRetry: z.boolean(),
  planStep: optional(
    z.strictObject({
      purpose: z.enum(['opinion', 'investigate', 'draft', 'review', 'aggregate']),
      output: z.enum(['opinion', 'contribution', 'final']),
      state: z.enum(['running', 'completed', 'stopped', 'awaiting_publication']),
    }),
  ),
  canHandoff: optional(z.boolean()),
  handoff: optional(roomHandoff),
  canFollowup: z.boolean().default(false),
})

const answerToken = z.string().regex(/^[0-9a-f]{64}$/)
function answerText(maxCodePoints: number) {
  return z
    .string()
    .min(1)
    .refine((value) => [...value].length <= maxCodePoints)
}
const prompt = answerText(8000)
const answerChoice = z.strictObject({
  index: z.number().int().min(0).max(31),
  label: answerText(200),
})
const roomConnectionRequirement = z.looseObject({
  version: z.literal(1),
  reason: z.enum(['missing', 'expired', 'scope_upgrade', 'owner_repair', 'transient']),
  resource: z.looseObject({
    type: z.enum(['mcp_server', 'tool', 'skill']),
    name: z.string().min(1),
  }),
  fixable_by: z.enum(['me', 'owner']),
})
const roomWaitAnswer = z.discriminatedUnion('kind', [
  z.strictObject({ kind: z.literal('text'), prompt, answerToken }),
  z.strictObject({
    kind: z.literal('option'),
    prompt,
    answerToken,
    options: z.array(answerChoice).min(1).max(32),
    allowsCustomText: z.literal(true).optional(),
  }),
  z.strictObject({
    kind: z.literal('options'),
    prompt,
    answerToken,
    options: z.array(answerChoice).min(2).max(32),
    minSelections: z.int().min(1).max(32),
    maxSelections: z.int().min(2).max(32),
  }).refine(({ options, minSelections, maxSelections }) => {
    return minSelections <= maxSelections && maxSelections <= options.length
  }),
  z.strictObject({
    kind: z.literal('connection'),
    answerToken,
    attempt: z.number().int().min(1).max(2_147_483_647),
    actions: z
      .array(z.enum(['retry', 'skip', 'cancel']))
      .min(1)
      .max(3),
    connection: optional(roomConnectionRequirement),
  }),
])

const waitApproval = z
  .strictObject({
    approvalId: id,
    tool: z.enum(['current_datetime', 'naver_search_news', 'ask_room_agent']),
    peer: optional(
      z.strictObject({
        targetName: z.string().min(1).max(100),
        question: z.string().min(1).max(8000),
      }),
    ),
    decisions: z.tuple([z.literal('approve'), z.literal('reject')]),
  })
  .refine((value) => (value.tool === 'ask_room_agent') === Boolean(value.peer))

export const roomProgress = z
  .strictObject({
    v: z.literal(1),
    id,
    assignmentId: id,
    version,
    text: z.string().min(1),
  })
  .refine((value) => value.id !== value.assignmentId)

export const roomItem = z
  .strictObject({
    id,
    kind: z.enum(['wait', 'result', 'file', 'supplement']),
    resultVersion: optional(version),
    assignmentId: id.nullish().transform((value) => value ?? null),
    messageId: id.nullish(),
    version,
    status: z.string().min(1),
    body: z
      .string()
      .nullish()
      .transform((value) => value ?? null),
    waitReason: optional(z.enum(['approval', 'question', 'connection'])),
    fileVersionId: optional(id),
    name: optionalLabel,
    mediaType: optionalLabel,
    byteSize: optional(z.number().int().nonnegative()),
    sha256: optional(z.string().regex(/^[a-f0-9]{64}$/i)),
    createdAt: optional(z.iso.datetime({ offset: true })),
    canPublish: optional(z.boolean()),
    answer: optional(roomWaitAnswer),
    canDecide: optional(z.literal(true)),
    approval: optional(waitApproval),
  })
  .refine(
    (value) =>
      !value.canDecide ||
      (value.kind === 'wait' &&
        value.status === 'pending' &&
        !!value.assignmentId &&
        !!value.waitReason),
  )
  .refine(
    (value) =>
      !value.approval ||
      (value.kind === 'wait' &&
        value.status === 'pending' &&
        value.canDecide === true &&
        !!value.assignmentId &&
        value.waitReason === 'approval' &&
        value.approval.approvalId === value.id),
  )
  .refine((value) => {
    if (!value.answer) return true
    const reason = value.answer.kind === 'connection' ? 'connection' : 'question'
    return (
      value.kind === 'wait' &&
      value.status === 'pending' &&
      value.waitReason === reason &&
      !!value.assignmentId
    )
  })
  .refine(
    (value) =>
      value.kind !== 'supplement' ||
      (value.status === 'needs_review' &&
        !!value.assignmentId &&
        value.version === 1 &&
        value.body === null &&
        !value.messageId &&
        !value.createdAt &&
        value.canPublish === undefined),
  )
  .refine((value) => !value.waitReason || value.kind === 'wait')
  .refine((value) => !value.canPublish || (value.kind === 'result' && value.status === 'preview'))
  .refine(
    (value) =>
      value.kind === 'file' ||
      (!value.fileVersionId &&
        !value.name &&
        !value.mediaType &&
        value.byteSize === undefined &&
        !value.sha256),
  )

export const roomScope = z.strictObject({
  version: z.literal(1),
  roomId: id,
  assignmentId: id.nullable(),
})
export const roomCursor = z.string().min(1)
export const roomPage = roomScope.extend({
  firstUnreadId: id.optional(),
  threadId: id.optional(),
  assignmentId: id.nullish().transform((value) => value ?? null),
  messages: z.array(roomMessage),
  assignments: z.array(roomAssignment),
  items: z.array(roomItem),
  progress: z.array(roomProgress).default([]),
  participants: z.array(participant),
  cursor: roomCursor,
  readWindow: z.strictObject({ token: roomCursor, rows: z.record(id, roomCursor) }).optional(),
  afterCursor: roomCursor.optional(),
  nextCursor: roomCursor.nullish().transform((value) => value ?? null),
})

export { author as roomTimelineAuthor, participant as roomRosterEntry }

export type RoomTimelineAuthor = z.infer<typeof author>
export type RoomRosterEntry = z.infer<typeof participant>
export type RoomTimelineMessage = z.infer<typeof roomMessage>
export type RoomTimelineAssignment = z.infer<typeof roomAssignment>
export type RoomWaitAnswer = z.infer<typeof roomWaitAnswer>
export type RoomTimelineProgress = z.infer<typeof roomProgress>
export type RoomTimelineItem = z.infer<typeof roomItem>
export type RoomPage = z.infer<typeof roomPage>
