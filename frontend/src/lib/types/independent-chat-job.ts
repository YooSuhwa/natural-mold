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
    'waiting_for_reply',
    'waiting_for_decision',
    'canceling',
    'canceled',
    'completed',
    'failed',
    'needs_review',
  ]),
  origin: z.enum(['user', 'agent']).optional(),
  model_name: z.string().nullish(),
  task_title: z.string().nullish(),
  created_at: z.string().nullish(),
  ended_at: z.string().nullish(),
})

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
  return [
    'queued',
    'running',
    'waiting_for_approval',
    'waiting_for_reply',
    'waiting_for_decision',
    'canceling',
  ].includes(job.status)
}
