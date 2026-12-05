import { z } from 'zod'
import { apiFetch } from './api-client'
import { restrictOfficeCollaboration, withRoomAvatar } from './office-room'
import { withOrgScopeSignal } from './org-scope-signal'
import { roomAssignment, roomPeerExchange, type RoomTimelineAssignment } from './room-types'

const canonicalId = z.guid().toLowerCase()
const batchSize = 50
const response = z.strictObject({
  assignments: z
    .array(
      roomAssignment.extend({
        peerExchanges: z.array(roomPeerExchange.omit({ question: true, reply: true })).optional(),
      }),
    )
    .max(batchSize),
})

/** Reauthorize historical rows within one organization generation, including rows that disappeared. */
export async function readOfficeHistoricalAssignments(
  roomId: string,
  ids: readonly string[],
  signal: AbortSignal,
): Promise<RoomTimelineAssignment[]> {
  const room = canonicalId.parse(roomId)
  const path = `/api/rooms/${room}/office-collaboration`
  const scoped = withOrgScopeSignal(path, signal) ?? signal
  scoped.throwIfAborted()
  const requested = ids.map((id) => canonicalId.parse(id))
  if (new Set(requested).size !== requested.length) throw new Error('Duplicate office history ID')

  const visible: RoomTimelineAssignment[] = []
  for (let index = 0; index < requested.length; index += batchSize) {
    const batch = requested.slice(index, index + batchSize)
    const query = new URLSearchParams({ assignment_ids: batch.join(',') })
    const value = await apiFetch<unknown>(`${path}?${query}`, { signal: scoped, cache: 'no-store' })
    scoped.throwIfAborted()
    const authorized = new Map<string, RoomTimelineAssignment>()
    const expected = new Set(batch)
    for (const row of response.parse(value).assignments) {
      if (!expected.delete(row.id)) throw new Error('Unexpected office history assignment')
      row.assignee = withRoomAvatar(room, row.assignee)
      restrictOfficeCollaboration(room, row.detailAllowed, row)
      authorized.set(row.id, row)
    }
    for (const id of batch) {
      const row = authorized.get(id)
      if (row) visible.push(row)
    }
  }
  return visible
}
