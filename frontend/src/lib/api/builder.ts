import { apiFetch } from './client'
import type { BuilderConversation, BuilderSession } from '@/lib/types'

export interface BuilderRoomReturn {
  room_id: string
  task_id: string
  request_id: string
  agent_id: string | null
  open: boolean
  own_request: boolean
  message_id: string
  confirmation_key: string | null
  new_work_key: string | null
  message: string | null
}

export const builderApi = {
  start: (
    userRequest: string,
    clientRequestId?: string,
    signal?: AbortSignal,
    roomOrigin?: { room_id: string; task_id: string },
  ) =>
    apiFetch<BuilderSession>('/api/builder', {
      method: 'POST',
      signal,
      body: JSON.stringify({
        user_request: userRequest,
        client_request_id: clientRequestId,
        room_origin: roomOrigin,
      }),
    }),

  getSession: (sessionId: string, signal?: AbortSignal) =>
    apiFetch<BuilderSession>(`/api/builder/${encodeURIComponent(sessionId)}`, { signal }),

  roomReturn: (sessionId: string, signal?: AbortSignal) =>
    apiFetch<BuilderRoomReturn>(`/api/builder/${encodeURIComponent(sessionId)}/room-return`, {
      signal,
    }),

  bindConversation: (sessionId: string, signal?: AbortSignal) =>
    apiFetch<BuilderConversation>(`/api/builder/${encodeURIComponent(sessionId)}/conversation`, {
      method: 'PUT',
      signal,
    }),
}
