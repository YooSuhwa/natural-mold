import type { MainContext } from '@/lib/ag-ui/moldy-agent-input'
import { z } from 'zod'
import type { ResourceContextReference } from '@/lib/chat/context/resource-context'
import { submitAgUiControl } from '@/lib/ag-ui/control-commands'
import { apiFetch } from './client'

const receiptSchema = z.object({
  id: z.string(),
  conversation_id: z.string(),
  run_id: z.string(),
  client_request_id: z.string(),
  sequence: z.number().int().positive(),
  text: z.string(),
  source: z.string().optional(),
  status: z.enum(['pending', 'held', 'applied', 'queued', 'needs_review']),
  created_at: z.string(),
  applied_at: z.string().nullable(),
  queued_input_id: z.string().nullable(),
  attachment_ids: z.array(z.string()).default([]),
  resources: z.array(z.record(z.string(), z.unknown())).default([]),
})

export type RunSteerReceipt = z.infer<typeof receiptSchema>

export interface RunSteerRequest {
  readonly main?: MainContext
  readonly runId: string
  readonly text: string
  readonly requestId: string
  readonly attachmentIds?: readonly string[]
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
    const accepted = await submitAgUiControl(conversationId, {
      operation: 'steer',
      ...(request.main ? { main: request.main } : {}),
      targetRunId: request.runId,
      requestId: request.requestId,
      text: request.text,
      queueIfCompleted: true,
      ...(request.attachmentIds?.length ? { attachmentIds: request.attachmentIds } : {}),
      ...(request.resourceContext?.length
        ? { resourceContext: { resources: request.resourceContext } }
        : {}),
    })
    const row = receiptSchema.parse(accepted.receipt)
    if (
      row.id !== accepted.receiptId ||
      row.client_request_id !== accepted.requestId ||
      row.conversation_id !== conversationId ||
      row.run_id !== request.runId ||
      row.status !== accepted.status
    ) {
      throw new Error('Steer receipt does not match the accepted instruction.')
    }
    return row
  },
}
