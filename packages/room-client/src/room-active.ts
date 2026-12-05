import { z } from 'zod'
import { apiFetch } from './api-client'
import { roomAssignment, roomPeerExchange, roomRosterEntry, roomTimelineAuthor } from './room-types'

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
  can_decide: z.boolean().optional(),
  wait_reason: z.string().optional(),
  thread_id: id.optional(),
  message_label: z.string().optional(),
})
const activePage = z.object({ items: z.array(activeAssignment) })
const collaboration = roomAssignment
  .pick({ requestId: true, planStep: true, handoff: true })
  .extend({
    peerExchanges: z.array(roomPeerExchange.omit({ question: true, reply: true })).optional(),
  })
const officeActiveAssignment = activeAssignment.extend({ collaboration: collaboration.optional() })
const officeActivePage = z.object({ items: z.array(officeActiveAssignment) })
const roster = z.object({ participants: z.array(roomRosterEntry) })
export const roomAgentMember = z.object({
  agent_id: id,
  role: z.enum(['member', 'researcher', 'writer', 'reviewer']),
  availability: z.enum(['available', 'unavailable']),
})
const members = z.object({ agents: z.array(roomAgentMember) })
export type ActiveAssignment = z.infer<typeof officeActiveAssignment>
export type RoomAgentMember = z.infer<typeof roomAgentMember>

export async function readRoomActiveAssignments(
  roomId: string,
  signal: AbortSignal,
  options: { includeDecisions?: boolean; includeCollaboration?: boolean } = {},
): Promise<ActiveAssignment[]> {
  const query = new URLSearchParams({ active: 'true' })
  if (options.includeDecisions) query.set('include_decisions', 'true')
  if (options.includeCollaboration) query.set('include_collaboration', 'true')
  const path = '/api/rooms/' + id.parse(roomId) + '/assignments?' + query
  const value = await apiFetch<unknown>(path, { signal, cache: 'no-store' })
  signal.throwIfAborted()
  return (options.includeCollaboration ? officeActivePage : activePage).parse(value).items
}

export async function readRoomStaff(roomId: string, signal: AbortSignal) {
  const path = '/api/rooms/' + id.parse(roomId)
  const read = (suffix: string) => apiFetch<unknown>(path + suffix, { signal, cache: 'no-store' })
  const [authors, participants, active] = await Promise.all([
    read('/authors').then((value) => roster.parse(value)),
    read('/participants').then((value) => members.parse(value)),
    readRoomActiveAssignments(roomId, signal),
  ])
  signal.throwIfAborted()
  return { authors: authors.participants, agents: participants.agents, assignments: active }
}
