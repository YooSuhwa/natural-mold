import { z } from 'zod'

import type { ConversationRunInput } from '@/lib/api/conversation-run-inputs'
import {
  parseConnectionRequirementList,
  refusalStatusOf,
  type ConnectionCheckFailedStatus,
  type ConnectionRequirement,
} from '@/lib/chat/connection-requirement'

const CONNECTION_WAIT_STATUSES = [
  'waiting',
  'verifying',
  'continuing',
  'released',
  'superseded',
  'canceled',
  'expired',
] as const
export type ConnectionWaitStatus = (typeof CONNECTION_WAIT_STATUSES)[number]

const CONNECTION_WAIT_TARGETS = ['input', 'retry', 'checkpoint'] as const
export type ConnectionWaitTarget = (typeof CONNECTION_WAIT_TARGETS)[number]

const CONNECTION_WAIT_OUTCOMES = [
  'unresolved',
  'check_unavailable',
  'continue_unavailable',
] as const
export type ConnectionWaitOutcome = (typeof CONNECTION_WAIT_OUTCOMES)[number]

export interface ConnectionWaitSlot {
  readonly interruptId: string
  readonly attempt: number
}

export interface ConnectionWait {
  readonly waitId: string
  readonly targetKind: ConnectionWaitTarget
  readonly status: ConnectionWaitStatus
  readonly continuation: string | null
  readonly lastOutcome: ConnectionWaitOutcome | null
  readonly continuationRunId: string | null
  readonly sourceRunId: string | null
  readonly inputId: string | null
  readonly requirements: readonly ConnectionRequirement[]
  readonly inputText: string | null
  readonly checkRequested: boolean
  readonly slots: readonly ConnectionWaitSlot[]
}

export type ConnectionWaitUpdate = Omit<ConnectionWait, 'sourceRunId' | 'inputId' | 'slots'>

export type SnapshotConnectionWait = Omit<ConnectionWait, 'inputText'>

export type QueueHoldingWait = Pick<ConnectionWait, 'waitId' | 'targetKind' | 'status' | 'inputId'>

export interface ConnectionWaitStart {
  readonly inputId: string
  readonly waitId: string
  readonly requirements: readonly ConnectionRequirement[]
}

const ACTIVE_STATUSES: ReadonlySet<ConnectionWaitStatus> = new Set([
  'waiting',
  'verifying',
  'continuing',
])

const nullableText = z
  .string()
  .min(1)
  .nullish()
  .transform((value) => value ?? null)
const outcome = z
  .enum(CONNECTION_WAIT_OUTCOMES)
  .nullish()
  .catch(null)
  .transform((value) => value ?? null)
const requirementList = z
  .array(z.unknown())
  .catch([])
  .transform((items) => parseConnectionRequirementList(items))
const checkRequested = z.boolean().catch(false)
const slotSchema = z.object({ interruptId: z.string().min(1), attempt: z.number().int() })
const slotList = z
  .array(z.unknown())
  .catch([])
  .transform((items) =>
    items.flatMap((item) => {
      const parsed = slotSchema.safeParse(item)
      return parsed.success ? [parsed.data] : []
    }),
  )

const waitResponseSchema = z
  .object({
    wait_id: z.string().min(1),
    target_kind: z.enum(CONNECTION_WAIT_TARGETS),
    status: z.enum(CONNECTION_WAIT_STATUSES),
    continuation: nullableText,
    last_outcome: outcome,
    continuation_run_id: nullableText,
    requirements: requirementList,
    expires_at: z.string().min(1),
    input_text: z
      .string()
      .nullish()
      .transform((value) => (value ? value : null)),
    check_requested: checkRequested,
  })
  .transform(
    (wait): ConnectionWaitUpdate => ({
      waitId: wait.wait_id,
      targetKind: wait.target_kind,
      status: wait.status,
      continuation: wait.continuation,
      lastOutcome: wait.last_outcome,
      continuationRunId: wait.continuation_run_id,
      requirements: wait.requirements,
      inputText: wait.input_text,
      checkRequested: wait.check_requested,
    }),
  )

const snapshotWaitSchema = z
  .object({
    waitId: z.string().min(1),
    targetKind: z.enum(CONNECTION_WAIT_TARGETS),
    status: z.enum(CONNECTION_WAIT_STATUSES),
    continuation: nullableText,
    lastOutcome: outcome,
    sourceRunId: nullableText,
    inputId: nullableText,
    continuationRunId: nullableText,
    requirements: requirementList,
    checkRequested,
    slots: slotList,
  })
  .transform(
    (wait): SnapshotConnectionWait => ({
      waitId: wait.waitId,
      targetKind: wait.targetKind,
      status: wait.status,
      continuation: wait.continuation,
      lastOutcome: wait.lastOutcome,
      continuationRunId: wait.continuationRunId,
      sourceRunId: wait.sourceRunId,
      inputId: wait.inputId,
      requirements: wait.requirements,
      checkRequested: wait.checkRequested,
      slots: wait.slots,
    }),
  )

export const connectionWaitListSchema = z
  .array(z.unknown())
  .catch([])
  .transform((items) =>
    items.flatMap((item) => {
      const parsed = snapshotWaitSchema.safeParse(item)
      return parsed.success ? [parsed.data] : []
    }),
  )

const waitStartSchema = z.object({
  inputId: z.string().min(1),
  connectionWait: z.object({ waitId: z.string().min(1), requirements: requirementList }),
})

export function parseConnectionWaitResponse(raw: unknown): ConnectionWaitUpdate {
  return waitResponseSchema.parse(raw)
}

export function parseConnectionWaitStart(raw: unknown): ConnectionWaitStart | null {
  const parsed = waitStartSchema.safeParse(raw)
  if (!parsed.success) return null
  const { inputId, connectionWait } = parsed.data
  return { inputId, waitId: connectionWait.waitId, requirements: connectionWait.requirements }
}

export function isActiveConnectionWait(wait: { readonly status: string }): boolean {
  return ACTIVE_STATUSES.has(wait.status as ConnectionWaitStatus)
}

export function awaitsOtherSlots(wait: Pick<ConnectionWait, 'status' | 'continuation'>): boolean {
  return wait.status === 'released' && wait.continuation === 'awaiting_other_slots'
}

export function awaitsOtherSlotsFor(
  wait: Pick<ConnectionWait, 'status' | 'continuation' | 'slots'>,
  interruptId: string | null | undefined,
  attempt: number | undefined,
): boolean {
  return (
    awaitsOtherSlots(wait) &&
    wait.slots.some((slot) => slot.interruptId === interruptId && slot.attempt === attempt)
  )
}

export type ConnectionWaitStatusKey =
  | 'checking'
  | 'connected'
  | 'otherSlots'
  | 'checkUnavailable'
  | 'continueUnavailable'
  | ConnectionCheckFailedStatus

export function connectionWaitStatus(
  wait: Pick<
    ConnectionWait,
    'status' | 'lastOutcome' | 'continuation' | 'requirements' | 'checkRequested'
  >,
): ConnectionWaitStatusKey | null {
  switch (wait.status) {
    case 'verifying':
      return 'checking'
    case 'continuing':
      return 'connected'
    case 'released':
      return wait.continuation === 'awaiting_other_slots' ? 'otherSlots' : 'connected'
    case 'waiting':
      if (wait.lastOutcome === 'check_unavailable') return 'checkUnavailable'
      if (wait.lastOutcome === 'continue_unavailable') return 'continueUnavailable'
      return wait.lastOutcome === 'unresolved' && wait.checkRequested
        ? refusalStatusOf(wait.requirements)
        : null
    default:
      return null
  }
}

export type ConnectionWaitEnding =
  | 'canceled'
  | 'superseded'
  | 'supersededInput'
  | 'supersededRetry'
  | 'expiredInput'
  | 'expiredRun'

interface EndedWait extends Pick<ConnectionWait, 'status' | 'targetKind' | 'continuation'> {
  readonly sourceRunId?: string | null
}

function retriedByUser(wait: EndedWait): boolean {
  return wait.targetKind === 'retry' && wait.continuation === 'retry_submitted'
}

export function connectionWaitEnding(
  wait: EndedWait,
  failedRunId?: string | null,
): ConnectionWaitEnding | null {
  switch (wait.status) {
    case 'canceled':
      return wait.targetKind === 'checkpoint' ? null : 'canceled'
    case 'expired':
      return wait.targetKind === 'input' ? 'expiredInput' : 'expiredRun'
    case 'superseded':
      if (wait.targetKind === 'input') return 'supersededInput'
      if (wait.targetKind === 'checkpoint' || retriedByUser(wait)) return null
      return wait.sourceRunId && wait.sourceRunId === failedRunId ? 'superseded' : 'supersededRetry'
    default:
      return null
  }
}

export function returnsConnectionWaitText(wait: EndedWait): boolean {
  return (
    (wait.targetKind === 'input' && (wait.status === 'expired' || wait.status === 'canceled')) ||
    (wait.targetKind === 'retry' && wait.status === 'superseded' && !retriedByUser(wait))
  )
}

type QueueOrder = Pick<
  ConversationRunInput,
  'id' | 'status' | 'source' | 'priority' | 'position' | 'created_at' | 'connection_wait'
>

function claimedBefore(row: QueueOrder, other: QueueOrder): boolean {
  const goal = Number(row.source === 'goal_followup') - Number(other.source === 'goal_followup')
  if (goal !== 0) return goal < 0
  if (row.priority !== other.priority) return row.priority > other.priority
  if (row.position !== other.position) return row.position < other.position
  return Date.parse(row.created_at) < Date.parse(other.created_at)
}

const NOTHING_HELD: ReadonlySet<string> = new Set()

export function awaitsOwnConnection(
  item: QueueOrder,
  waits: readonly QueueHoldingWait[] = [],
): boolean {
  const own = item.connection_wait
  return (
    item.status === 'pending' &&
    !!own &&
    isActiveConnectionWait(own) &&
    !waits.some((wait) => wait.waitId === own.wait_id && !isActiveConnectionWait(wait))
  )
}

export function connectionHeldInputIds(
  items: readonly QueueOrder[],
  waits: readonly QueueHoldingWait[] = [],
): ReadonlySet<string> {
  const retried = new Set(
    waits.flatMap((wait) =>
      wait.targetKind === 'retry' && wait.inputId && isActiveConnectionWait(wait)
        ? [wait.inputId]
        : [],
    ),
  )
  const pending = items.filter((item) => item.status === 'pending')
  const targets = items.filter((item) => retried.has(item.id) || awaitsOwnConnection(item, waits))
  if (targets.length === 0) return NOTHING_HELD
  return new Set(
    pending
      .filter((item) => targets.some((target) => !claimedBefore(item, target)))
      .map((item) => item.id),
  )
}

export interface ConnectionWaitSignal extends ConnectionWaitStart {
  readonly conversationId: string
}

type Listener = (signal: ConnectionWaitSignal) => void

const listeners = new Set<Listener>()

export function onConnectionWait(listener: Listener): () => void {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}

export function announceConnectionWait(signal: ConnectionWaitSignal): void {
  for (const listener of listeners) listener(signal)
}
