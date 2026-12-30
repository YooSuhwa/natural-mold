import { apiFetch } from './client'
import type { ShareLink, SharedConversationView } from '@/lib/types/share'

export const sharesApi = {
  getActive: (conversationId: string) =>
    apiFetch<ShareLink | null>(`/api/conversations/${conversationId}/share`),

  create: (conversationId: string) =>
    apiFetch<ShareLink>(`/api/conversations/${conversationId}/share`, {
      method: 'POST',
    }),

  update: (conversationId: string) =>
    apiFetch<ShareLink>(`/api/conversations/${conversationId}/share`, {
      method: 'PUT',
    }),

  revoke: (conversationId: string) =>
    apiFetch<void>(`/api/conversations/${conversationId}/share`, {
      method: 'DELETE',
    }),

  getPublic: (shareToken: string, signal?: AbortSignal) =>
    apiFetch<SharedConversationView>(`/api/shares/${shareToken}`, { signal, cache: 'no-store' }),
}
