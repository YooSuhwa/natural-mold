import { apiFetch } from './client'
import type { MessageFeedbackRow } from '@/lib/types'

export const feedbackApi = {
  set: (messageId: string, rating: 'up' | 'down', conversationId: string) =>
    apiFetch<MessageFeedbackRow>(`/api/messages/${messageId}/feedback`, {
      method: 'POST',
      body: JSON.stringify({ rating, conversation_id: conversationId }),
    }),
  clear: (messageId: string) =>
    apiFetch<void>(`/api/messages/${messageId}/feedback`, {
      method: 'DELETE',
    }),
  listForConversation: (conversationId: string) =>
    apiFetch<MessageFeedbackRow[]>(`/api/conversations/${conversationId}/feedback`),
}
