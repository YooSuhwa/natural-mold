import { apiFetch } from './client'
import type { RoomAgentWorkPage, RoomWorkGroup, RoomWorkPage } from '@/lib/types/room-work'
import type {
  RoomAgentCandidate,
  RoomAgentInvite,
  RoomAgentUpdate,
  RoomAgentParticipant,
  RoomCreateResult,
  RoomDetail,
  RoomGovernance,
  RoomLifecycle,
  RoomListFilter,
  RoomPage,
  RoomParticipants,
  RoomUpdate,
} from '@/lib/types/room'

const base = '/api/rooms'
const roomPath = (id: string) => `${base}/${encodeURIComponent(id)}`
const agentPath = (id: string, agentId: string) =>
  `${roomPath(id)}/agents/${encodeURIComponent(agentId)}`

function read<T>(path: string, signal?: AbortSignal) {
  return apiFetch<T>(path, { cache: 'no-store', signal })
}

export const roomsApi = {
  async hasVisibleRooms(signal?: AbortSignal) {
    const page = await read<RoomPage>(`${base}?limit=1&include_archived=true`, signal)
    return page.items.length > 0
  },
  list(filter: RoomListFilter, signal?: AbortSignal) {
    const params = new URLSearchParams()
    params.set('limit', String(filter.limit ?? 50))
    if (filter.activity) params.set('activity', 'true')
    if (filter.attention) params.set('attention', 'true')
    if (filter.offset) params.set('offset', String(filter.offset))
    if (filter.archived) params.set('archived', 'true')
    if (filter.search) params.set('search', filter.search)
    if (filter.include_room_id) params.set('include_room_id', filter.include_room_id)
    return read<RoomPage>(`${base}?${params}`, signal)
  },
  create: (requestId: string, signal?: AbortSignal) =>
    apiFetch<RoomCreateResult>(base, {
      method: 'POST',
      body: JSON.stringify({ request_id: requestId }),
      signal,
    }),
  detail: (id: string, signal?: AbortSignal) => read<RoomDetail>(roomPath(id), signal),
  agentHistory: (
    roomId: string,
    agentId: string,
    current: boolean,
    offset: number,
    limit: number,
    signal?: AbortSignal,
  ) =>
    read<RoomAgentWorkPage>(
      `${agentPath(roomId, agentId)}/assignments?${new URLSearchParams({ current: String(current), offset: String(offset), limit: String(limit) })}`,
      signal,
    ),
  workItems: (
    id: string,
    group: RoomWorkGroup,
    offset: number,
    limit: number,
    signal?: AbortSignal,
    proposal?: string,
  ) =>
    read<RoomWorkPage>(
      `${roomPath(id)}/work-items?${new URLSearchParams({ group, offset: String(offset), limit: String(limit), ...(proposal && { proposal }) })}`,
      signal,
    ),
  governance: (id: string, signal?: AbortSignal) =>
    read<RoomGovernance>(`${roomPath(id)}/governance`, signal),
  update: (id: string, body: RoomUpdate) =>
    apiFetch<RoomDetail>(roomPath(id), { method: 'PATCH', body: JSON.stringify(body) }),
  archive: (id: string) => apiFetch<RoomLifecycle>(`${roomPath(id)}/archive`, { method: 'POST' }),
  restore: (id: string) => apiFetch<RoomLifecycle>(`${roomPath(id)}/restore`, { method: 'POST' }),
  remove: (id: string) => apiFetch<void>(roomPath(id), { method: 'DELETE' }),
  participants: (id: string, signal?: AbortSignal) =>
    read<RoomParticipants>(`${roomPath(id)}/participants`, signal),
  agentCandidates: (id: string, search: string, signal?: AbortSignal) => {
    const params = new URLSearchParams({ limit: '50' })
    if (search) params.set('search', search)
    return read<{ items: RoomAgentCandidate[] }>(
      `${roomPath(id)}/agent-candidates?${params}`,
      signal,
    )
  },
  inviteAgent: (id: string, body: RoomAgentInvite) =>
    apiFetch<RoomAgentParticipant>(`${roomPath(id)}/agents`, {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  updateAgent: (id: string, { agent_id, role, is_team_lead }: RoomAgentUpdate) =>
    apiFetch<RoomAgentParticipant>(agentPath(id, agent_id), {
      method: 'PATCH',
      body: JSON.stringify({ role, is_team_lead }),
    }),
  removeAgent: (id: string, agentId: string) =>
    apiFetch<void>(agentPath(id, agentId), { method: 'DELETE' }),
}
