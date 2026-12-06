import { z } from 'zod'
import { apiFetch } from './api-client'
import { roomAssignment } from './room-types'

const id = z.guid()
const history = z.object({
  items: z.array(z.object({
    assignment: roomAssignment,
    message_label: z.string(),
  })),
  has_more: z.boolean(),
})
const record = z.object({
  assignment_id: id,
  attempt_no: z.number().int().positive(),
  moments: z.array(z.object({ state: z.string(), at: z.iso.datetime() })),
  runs: z.array(z.object({
    id,
    status: z.string(),
    started_at: z.iso.datetime(),
    plan: z.array(z.object({
      content: z.string(),
      status: z.enum(['pending', 'in_progress', 'completed']),
    })),
    tools: z.array(z.object({
      name: z.string(),
      status: z.enum(['running', 'completed', 'failed']),
      at: z.iso.datetime(),
    })),
  })),
})

export type OfficeWorkRecord = z.infer<typeof record>
export type OfficeHistoryItem = z.infer<typeof history>['items'][number]

export async function readOfficeAgentHistory(
  room: string, agent: string, current: boolean, offset: number, signal: AbortSignal,
) {
  return history.parse(await apiFetch(
    '/api/rooms/' + id.parse(room) + '/agents/' + id.parse(agent) + '/assignments?' +
      new URLSearchParams({ current: String(current), offset: String(offset), limit: '10' }),
    { signal, cache: 'no-store' },
  ))
}

export async function readOfficeWorkRecord(
  room: string, assignment: string, attempt: number, signal: AbortSignal,
): Promise<OfficeWorkRecord> {
  const result = record.parse(await apiFetch(
    '/api/rooms/' + id.parse(room) + '/assignments/' + id.parse(assignment) +
      '/office-record?' + new URLSearchParams({ attempt_no: String(attempt) }),
    { signal, cache: 'no-store' },
  ))
  if (result.assignment_id !== assignment || result.attempt_no !== attempt)
    throw new Error('Unexpected office assignment record')
  return result
}
