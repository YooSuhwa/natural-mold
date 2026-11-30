import { z } from 'zod'

export const independentJobSchema = z.object({
  id: z.uuid(),
  parent_agent_id: z.uuid(),
  parent_conversation_id: z.uuid(),
  parent_run_id: z.uuid(),
  child_agent_id: z.uuid(),
  child_agent_name: z.string(),
  child_conversation_id: z.uuid(),
  child_run_id: z.uuid(),
  reason_code: z.string().nullish(),
  status: z.enum([
    'queued',
    'running',
    'waiting_for_approval',
    'canceling',
    'canceled',
    'completed',
    'failed',
    'needs_review',
  ]),
  // `agent`: the parent agent started it with a tool; missing or `user`: the chat screen.
  origin: z.enum(['user', 'agent']).optional(),
  // The child agent's model, shown on the task card.
  model_name: z.string().nullish(),
})

/** An expanded task card: tool names of the latest steps (never their arguments) and the answer. */
export const independentJobProgressSchema = z.object({
  job: independentJobSchema,
  steps: z.array(z.string()),
  step_count: z.number().int().nonnegative(),
  answer: z.string().nullish(),
})

export const independentJobListSchema = z.object({
  enabled: z.boolean(),
  parent_job: independentJobSchema.nullable(),
  jobs: z.array(independentJobSchema),
  targets: z.array(z.object({ id: z.uuid(), name: z.string() })),
})

export type IndependentChatJob = z.infer<typeof independentJobSchema>
export type IndependentJobList = z.infer<typeof independentJobListSchema>
export type IndependentJobProgress = z.infer<typeof independentJobProgressSchema>

export function isOpenIndependentJob(job: IndependentChatJob): boolean {
  return ['queued', 'running', 'waiting_for_approval', 'canceling'].includes(job.status)
}
