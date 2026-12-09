import { z } from 'zod'
import { apiFetch } from './client'

const inboxItemSchema = z.object({
  id: z.string(),
  kind: z.enum(['input', 'steer']),
  source: z.string(),
  status: z.enum(['pending', 'held', 'needs_review']),
  placement: z.enum(['next_run', 'running', 'held']),
  text: z.string().nullable(),
  run_id: z.string().nullable(),
  sender_conversation_id: z.string().nullable(),
  sender_run_id: z.string().nullable(),
  sender_task_id: z.string().nullable(),
  created_at: z.string(),
})

export type ConversationInboxItem = z.infer<typeof inboxItemSchema>

export const conversationInboxApi = {
  async list(conversationId: string, signal?: AbortSignal): Promise<ConversationInboxItem[]> {
    const path = `/api/conversations/${encodeURIComponent(conversationId)}/inbox`
    return z.array(inboxItemSchema).parse(await apiFetch<unknown>(path, { signal }))
  },
}
