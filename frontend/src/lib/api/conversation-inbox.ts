import { z } from 'zod'
import { apiFetch } from './client'

/** Mirrors `backend/app/schemas/conversation_inbox.py`. */
const inboxItemSchema = z.object({
  id: z.string(),
  // `steer`: given to the working run; `input`: starts a later run.
  kind: z.enum(['input', 'steer']),
  source: z.string(),
  status: z.enum(['pending', 'held', 'needs_review']),
  // `running`: at the run's next model call; `held`: after the user's decision.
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
  /** Everything waiting in the conversation, whoever sent it, in the order it is taken. */
  async list(conversationId: string, signal?: AbortSignal): Promise<ConversationInboxItem[]> {
    const path = `/api/conversations/${encodeURIComponent(conversationId)}/inbox`
    return z.array(inboxItemSchema).parse(await apiFetch<unknown>(path, { signal }))
  },
}
