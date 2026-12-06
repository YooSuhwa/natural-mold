import { z } from 'zod'
import { apiFetch, apiFetchResponse } from './api-client'
import { throwApiError } from './api-errors'

const id = z.guid()
const candidate = z.object({ agent_id: id, display_name: z.string() })

export type OfficeCandidate = z.infer<typeof candidate>
const model = z.object({ id, display_name: z.string(), is_default: z.boolean() })
export type OfficeCreationModel = z.infer<typeof model>

export async function readOfficeCreationModels(signal: AbortSignal) {
  return z.array(model).parse(await apiFetch('/api/models', { signal, cache: 'no-store' }))
}

export async function readOfficeCreationAccess(signal: AbortSignal): Promise<boolean> {
  const response = await apiFetchResponse('/api/agents/creation-access', { signal, cache: 'no-store' })
  if (response.status === 403) return false
  if (!response.ok) await throwApiError(response, 'AGENT_CREATION_ACCESS_FAILED')
  return response.status === 204
}

export async function createOfficeAgent(input: {
  name: string
  description: string
  system_prompt: string
  model_id: string
}, signal: AbortSignal) {
  const created = await apiFetch('/api/agents', {
    method: 'POST',
    body: JSON.stringify(input),
    signal,
  })
  return z.object({ id }).parse(created).id
}

function roomPath(room: string) {
  return '/api/rooms/' + id.parse(room)
}

export async function readOfficeCandidates(room: string, search: string, signal: AbortSignal, created: string | null) {
  const query = new URLSearchParams(created ? { agent_id: id.parse(created), limit: '1' } : { search, limit: '50' })
  const path = roomPath(room) + '/agent-candidates?' + query
  return z.object({ items: z.array(candidate) }).parse(
    await apiFetch(path, { signal, cache: 'no-store' }),
  ).items
}

export async function inviteOfficeAgent(room: string, agent: string, signal: AbortSignal) {
  const response = await apiFetchResponse(roomPath(room) + '/agents', {
    method: 'POST',
    body: JSON.stringify({ agent_id: id.parse(agent), role: 'member' }),
    signal,
  })
  if (!response.ok) await throwApiError(response, 'ROOM_INVITE_FAILED')
  const member = candidate.parse(await response.json())
  if (member.agent_id !== agent || ![200, 201].includes(response.status))
    throw new Error('Unexpected room membership receipt')
  return { member, added: response.status === 201 }
}
