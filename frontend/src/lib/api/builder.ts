import { apiFetch } from './client'
import type { BuilderConversation, BuilderSession } from '@/lib/types'

export const builderApi = {
  start: (userRequest: string, clientRequestId?: string, signal?: AbortSignal) =>
    apiFetch<BuilderSession>('/api/builder', {
      method: 'POST',
      signal,
      body: JSON.stringify({ user_request: userRequest, client_request_id: clientRequestId }),
    }),

  getSession: (sessionId: string, signal?: AbortSignal) =>
    apiFetch<BuilderSession>(`/api/builder/${encodeURIComponent(sessionId)}`, { signal }),

  bindConversation: (sessionId: string, signal?: AbortSignal) =>
    apiFetch<BuilderConversation>(`/api/builder/${encodeURIComponent(sessionId)}/conversation`, {
      method: 'PUT',
      signal,
    }),
}
