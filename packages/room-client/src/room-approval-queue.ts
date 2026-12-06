import { z } from 'zod'
import { apiFetch } from './api-client'
import { roomTimelineAuthor } from './room-types'

export const roomApprovalPageSize = 6
const id = z.guid()
const approvalItem = z.strictObject({
  kind: z.literal('approval'),
  target_id: id,
  assignment_id: id,
  thread_id: id,
  message_id: id,
  request_id: id,
  task_id: id,
  attempt_no: z.number().int().positive(),
  assignee: roomTimelineAuthor.nullish(),
  message_label: z.string(),
  detail_allowed: z.boolean(),
  proposal: z.null().optional(),
  routing_choices: z.null().optional(),
  can_build_agent: z.literal(false).optional(),
  can_retry: z.literal(false).optional(),
})

const approvalPage = z.strictObject({
  group: z.literal('decisions'),
  total: z.number().int().nonnegative(),
  items: z.array(approvalItem).max(roomApprovalPageSize),
})

export async function readRoomApprovals(roomId: string, offset: number, signal: AbortSignal) {
  const query = new URLSearchParams({
    group: 'decisions', kind: 'approval',
    offset: String(offset), limit: String(roomApprovalPageSize),
  })
  const value = await apiFetch<unknown>(`/api/rooms/${id.parse(roomId)}/work-items?${query}`, {
    signal, cache: 'no-store',
  })
  signal.throwIfAborted()
  const page = approvalPage.parse(value)
  const items = page.items.map(row => ({
    id: row.target_id,
    assignmentId: row.assignment_id,
    agentId: row.assignee?.kind === 'agent' ? row.assignee.id : undefined,
    threadId: row.thread_id,
    messageId: row.message_id,
    label: row.message_label || undefined,
    canOpen: row.detail_allowed,
    taskId: row.task_id,
    attempt: row.attempt_no,
  }))
  if (items.length !== Math.max(0, Math.min(roomApprovalPageSize, page.total - offset)) ||
    new Set(items.map(row => row.id)).size !== items.length)
    throw new Error('Inconsistent approval page')
  return { items, total: page.total }
}
