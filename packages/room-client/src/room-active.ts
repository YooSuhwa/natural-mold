import { z } from 'zod'
import { apiFetch } from './api-client'
import { roomRosterEntry, roomTimelineAuthor } from './room-types'

const id = z.guid()
const activeAssignment = z.strictObject({
  assignment_id: id,
  task_id: id,
  message_id: id,
  attempt_no: z.number().int().positive(),
  version: z.number().int().positive(),
  status: z.enum(['queued', 'running', 'waiting']),
  assignee: roomTimelineAuthor,
  detail_allowed: z.boolean(),
  wait_reason: z.string().optional(),
  thread_id: id.optional(),
  message_label: z.string().optional(),
})
const activePage = z.object({ items: z.array(activeAssignment) })
const roster = z.object({ participants: z.array(roomRosterEntry) })
const members = z.object({
  agents: z.array(
    z.object({
      agent_id: id,
      role: z.enum(['member', 'researcher', 'writer', 'reviewer']),
      availability: z.enum(['available', 'unavailable']),
    }),
  ),
})
export type ActiveAssignment = z.infer<typeof activeAssignment>
export type RoomAgentMember = z.infer<typeof members>['agents'][number]

export async function readRoomStaff(roomId: string, signal: AbortSignal) {
  const path = '/api/rooms/' + id.parse(roomId)
  const read = (suffix: string) => apiFetch<unknown>(path + suffix, { signal, cache: 'no-store' })
  const [authors, participants, active] = await Promise.all([
    read('/authors').then((value) => roster.parse(value)),
    read('/participants').then((value) => members.parse(value)),
    read('/assignments?active=true').then((value) => activePage.parse(value)),
  ])
  signal.throwIfAborted()
  return { authors: authors.participants, agents: participants.agents, assignments: active.items }
}
