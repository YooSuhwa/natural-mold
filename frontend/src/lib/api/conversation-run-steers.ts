import { z } from 'zod'
import type { ResourceContextReference } from '@/lib/chat/context/resource-context'
import { apiFetch } from './client'

const receiptSchema = z.object({
  id: z.string(),
  conversation_id: z.string(),
  run_id: z.string(),
  client_request_id: z.string(),
  sequence: z.number().int().positive(),
  text: z.string(),
  // `user_steer` is what the user typed; anything else was sent by an agent.
  source: z.string().optional(),
  status: z.enum(['pending', 'held', 'applied', 'queued', 'needs_review']),
  created_at: z.string(),
  applied_at: z.string().nullable(),
  queued_input_id: z.string().nullable(),
  // Older servers send neither. `resources` are the references as named, never their text.
  attachment_ids: z.array(z.string()).default([]),
  resources: z.array(z.record(z.string(), z.unknown())).default([]),
})

export type RunSteerReceipt = z.infer<typeof receiptSchema>

export interface RunSteerRequest {
  readonly runId: string
  readonly text: string
  readonly requestId: string
  /** Completed upload IDs. Sent only when there are some. */
  readonly attachmentIds?: readonly string[]
  /** The selected references, as the normal send puts them in its run config. */
  readonly resourceContext?: readonly ResourceContextReference[]
}

export const RUN_STEER_PAGE_SIZE = 50

export const conversationRunSteersApi = {
  async list(conversationId: string, signal?: AbortSignal): Promise<RunSteerReceipt[]> {
    const path = `/api/conversations/${encodeURIComponent(conversationId)}/steers`
    return z.array(receiptSchema).parse(await apiFetch<unknown>(path, { signal }))
  },
  async listBefore(
    conversationId: string,
    before: number,
    signal?: AbortSignal,
  ): Promise<RunSteerReceipt[]> {
    const query = new URLSearchParams({
      before_sequence: String(before),
      limit: String(RUN_STEER_PAGE_SIZE),
    })
    const path = `/api/conversations/${encodeURIComponent(conversationId)}/steers?${query}`
    return z.array(receiptSchema).parse(await apiFetch<unknown>(path, { signal }))
  },
  async submit(conversationId: string, request: RunSteerRequest): Promise<RunSteerReceipt> {
    const path = `/api/conversations/${encodeURIComponent(conversationId)}/runs/${encodeURIComponent(request.runId)}/steers`
    return receiptSchema.parse(
      await apiFetch<unknown>(path, {
        method: 'POST',
        body: JSON.stringify({
          client_request_id: request.requestId,
          text: request.text,
          queue_if_completed: true,
          // A text-only instruction stays the same request it was before attachments.
          ...(request.attachmentIds?.length
            ? { attachments: request.attachmentIds.map((id) => ({ id })) }
            : {}),
          ...(request.resourceContext?.length ? { resource_context: request.resourceContext } : {}),
        }),
      }),
    )
  },
}
