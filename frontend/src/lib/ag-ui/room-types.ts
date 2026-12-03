import { z } from 'zod'

export type { RoomCommand, RoomCommandReceipt } from './room-command'

const id = z.guid()
const version = z.number().int().positive().max(Number.MAX_SAFE_INTEGER)
const optionalLabel = z.string().min(1).optional()
const identityFields = {
  avatarRef: optionalLabel,
  roleLabel: optionalLabel,
  ownerDisplayName: optionalLabel,
  publicSuffix: optionalLabel,
}

const author = z
  .strictObject({
    v: z.literal(1),
    kind: z.enum(['user', 'agent', 'system', 'anonymous', 'unverified']),
    id: id.optional(),
    displayName: optionalLabel,
    currentDisplayName: optionalLabel,
    ...identityFields,
    isSelf: z.boolean(),
  })
  .refine((value) => {
    if (value.kind === 'user' || value.kind === 'agent') {
      return Boolean(value.id && value.displayName) && (!value.isSelf || value.kind === 'user')
    }
    return !value.isSelf && Object.keys(value).every((key) => ['v', 'kind', 'isSelf'].includes(key))
  })

const participant = z.strictObject({
  v: z.literal(1),
  kind: z.enum(['user', 'agent']),
  id,
  displayName: z.string().min(1),
  currentDisplayName: optionalLabel,
  ...identityFields,
  isSelf: z.boolean(),
  canMention: z.boolean(),
  canRequest: z.boolean(),
})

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
    canEdit: z.boolean(),
    canDelete: z.boolean(),
    canHide: z.boolean(),
  })
  .refine(
    (value) =>
      value.state === 'posted' ||
      value.state === 'edited' ||
      (value.body === null && value.mentions.length === 0),
  )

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
  detailAllowed: z.boolean(),
  canCancel: z.boolean(),
  canPublish: z.boolean(),
  canRetry: z.boolean(),
})

export const roomItem = z
  .strictObject({
    id,
    kind: z.enum(['wait', 'result', 'file']),
    assignmentId: id.nullish().transform((value) => value ?? null),
    messageId: id.nullish(),
    version,
    status: z.string().min(1),
    body: z
      .string()
      .nullish()
      .transform((value) => value ?? null),
    waitReason: z.enum(['approval', 'question', 'connection']).optional(),
    fileVersionId: id.optional(),
    name: optionalLabel,
    mediaType: optionalLabel,
    byteSize: z.number().int().nonnegative().optional(),
    sha256: z
      .string()
      .regex(/^[a-f0-9]{64}$/i)
      .optional(),
    createdAt: z.iso.datetime({ offset: true }).optional(),
    canPublish: z.boolean().optional(),
  })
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
  assignmentId: id.nullish().transform((value) => value ?? null),
})
export const roomCursor = z.string().min(1)
export const roomPage = roomScope.extend({
  messages: z.array(roomMessage),
  assignments: z.array(roomAssignment),
  items: z.array(roomItem),
  participants: z.array(participant),
  cursor: roomCursor,
  nextCursor: roomCursor.nullish().transform((value) => value ?? null),
})

export type RoomTimelineAuthor = z.infer<typeof author>
export type RoomMessageAuthor = RoomTimelineAuthor
export type RoomRosterEntry = z.infer<typeof participant>
export type RoomChatParticipant = RoomRosterEntry
export type RoomTimelineMessage = z.infer<typeof roomMessage>
export type RoomTimelineAssignment = z.infer<typeof roomAssignment>
export type RoomTimelineItem = z.infer<typeof roomItem>
export type RoomPage = z.infer<typeof roomPage>
