import { z } from 'zod'
import { apiFetch } from './api-client'
import { parseAppearanceRecord, type AppearanceRecord } from './appearance'
import {
  readRoomActiveAssignments,
  roomAgentMember,
  type ActiveAssignment,
  type RoomAgentMember,
} from './room-active'
import { isRoomAuthorAvatarRef } from './room-avatar-ref'
import { roomRosterEntry, type RoomRosterEntry, type RoomTimelineAssignment } from './room-types'

const id = z.guid()
const pendingRequest = z.object({ message_id: id, received_at: z.iso.datetime({ offset: true }) })
export type OfficePendingRequest = z.infer<typeof pendingRequest>
const roster = z.object({
  room_name: z.string().nullable(),
  read_only: z.boolean(),
  permissions: z.array(z.string()),
  participants: z.array(roomRosterEntry),
  pending_requests: z.array(pendingRequest).default([]),
  agents: z.array(roomAgentMember),
  appearances: z.array(z.looseObject({ agent_id: id })),
})

export interface OfficeEmployee {
  agentId: string
  name: string
  author: RoomRosterEntry
  role: RoomAgentMember['role']
  availability: RoomAgentMember['availability']
  record: AppearanceRecord
}

export interface OfficeRoster {
  authors: RoomRosterEntry[]
  agents: RoomAgentMember[]
  employees: OfficeEmployee[]
  roomName: string | null
  permissions: string[]
  pendingRequests?: readonly OfficePendingRequest[]
  readOnly: boolean
}

function byAgentId<T extends { agent_id: string }>(rows: T[]): Map<string, T> {
  const entries = new Map(rows.map((row) => [row.agent_id, row]))
  if (entries.size !== rows.length) throw new Error('Duplicate office agent ID')
  return entries
}

export function withRoomAvatar<T extends { kind: string; id?: string; avatarRef?: string }>(
  roomId: string,
  author: T,
): T {
  const { kind, id, avatarRef } = author
  if (
    !avatarRef ||
    (id &&
      (kind === 'agent' || kind === 'user') &&
      isRoomAuthorAvatarRef(roomId, kind, id, avatarRef))
  )
    return author
  const safe = { ...author }
  delete safe.avatarRef
  return safe
}

export function restrictOfficeCollaboration(
  roomId: string,
  detailAllowed: boolean,
  collaboration: Pick<RoomTimelineAssignment, 'peerExchanges' | 'planStep' | 'handoff'>,
) {
  for (const exchange of collaboration.peerExchanges ?? []) {
    exchange.recipient = withRoomAvatar(roomId, exchange.recipient)
  }
  if (!detailAllowed) {
    delete collaboration.planStep
    delete collaboration.handoff
  }
}

/** The server includes appearance rows for every visible agent, including those without a saved outfit. */
export function parseOfficeRoster(roomId: string, value: unknown): OfficeRoster {
  const result = roster.parse(value)
  if (!result.permissions.includes('can_view')) throw new Error('Missing room view permission')
  const members = byAgentId(result.agents)
  const appearances = byAgentId(result.appearances)
  const seen = new Set<string>()
  const employees: OfficeEmployee[] = []
  const authors = result.participants.map((participant) => {
    const { kind, id: participantId } = participant
    const key = `${kind}:${participantId}`
    if (seen.has(key)) throw new Error('Duplicate office participant')
    seen.add(key)

    const author = withRoomAvatar(roomId, participant)
    if (result.read_only) {
      author.canMention = false
      author.canRequest = false
    }
    if (kind === 'agent') {
      const member = members.get(participantId)
      const row = appearances.get(participantId)
      if (!member || !row) throw new Error('Incomplete office employee')
      const record = parseAppearanceRecord(row, participantId)
      if (result.read_only) record.can_edit = false
      employees.push({
        agentId: participantId,
        name: author.displayName,
        author,
        role: member.role,
        availability: member.availability,
        record,
      })
    }
    return author
  })
  if (appearances.size !== employees.length)
    throw new Error('Appearance has no visible office employee')
  if (
    result.agents.some(
      (member) => member.availability === 'available' && !appearances.has(member.agent_id),
    )
  ) {
    throw new Error('Available office member is missing from the roster')
  }
  return {
    authors,
    agents: result.agents,
    employees,
    roomName: result.room_name,
    permissions: result.permissions,
    readOnly: result.read_only,
    pendingRequests: result.pending_requests,
  }
}

export async function readOfficeRoster(roomId: string, signal: AbortSignal): Promise<OfficeRoster> {
  const path = '/api/rooms/' + id.parse(roomId) + '/office-roster'
  const value = await apiFetch<unknown>(path, { signal, cache: 'no-store' })
  signal.throwIfAborted()
  return parseOfficeRoster(roomId, value)
}

export async function readOfficeActiveAssignments(
  roomId: string,
  signal: AbortSignal,
): Promise<ActiveAssignment[]> {
  const rows = await readRoomActiveAssignments(roomId, signal, {
    includeDecisions: true,
    includeCollaboration: true,
  })
  const ids = new Set(rows.map((row) => row.assignment_id))
  if (ids.size !== rows.length) throw new Error('Duplicate active office assignment')
  for (const row of rows) {
    row.assignee = withRoomAvatar(roomId, row.assignee)
    if (row.collaboration)
      restrictOfficeCollaboration(roomId, row.detail_allowed, row.collaboration)
  }
  return rows
}
