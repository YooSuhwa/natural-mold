import { z } from 'zod'
import { apiFetch } from './api-client'

const id = z.guid()
const step = z.object({
  agent_id: id,
  purpose: z.enum(['opinion', 'investigate', 'draft', 'review', 'aggregate']),
})
const assignmentChoice = z.object({
  kind: z.literal('unassigned'),
  message_id: id,
  task_id: id,
  routing_choices: z.object({
    candidate_ids: z.array(id),
    can_request_opinions: z.boolean().optional(),
    recommended_id: id.nullish(),
    plan_token: z.string().regex(/^[a-f0-9]{64}$/).nullish(),
    plan: z.object({
      product: z.enum(['opinions', 'synthesis']),
      parallel: z.array(step),
      following: z.array(step),
    }).nullish(),
    no_action_suggested: z.boolean().optional(),
  }).nullish(),
})
const page = z.object({
  group: z.literal('unassigned'),
  items: z.array(assignmentChoice),
  total: z.number().int().nonnegative(),
})
export type OfficeRoutingChoice = z.infer<typeof assignmentChoice>

export async function readOfficeRoutingChoice(room: string, message: string, signal: AbortSignal) {
  const path = '/api/rooms/' + id.parse(room) + '/work-items'
  const messageId = id.parse(message)
  let offset = 0
  while (true) {
    const query = new URLSearchParams({ group: 'unassigned', offset: String(offset), limit: '20' })
    const result = page.parse(await apiFetch(path + '?' + query, { signal, cache: 'no-store' }))
    signal.throwIfAborted()
    const match = result.items.find(row => row.message_id === messageId)
    offset += result.items.length
    if (match || !result.items.length || offset >= result.total) return match ?? null
  }
}
