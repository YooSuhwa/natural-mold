export type WorkflowNodeType =
  | 'start'
  | 'agent'
  | 'decision_bool'
  | 'approval'
  | 'transform'
  | 'output'
  | 'fail'
  | 'switch'
  | 'llm'
  | 'ask'
  | 'notify'
  | 'for_each'
  | 'parallel'
  | 'tool'

export type FixedExit =
  | 'true'
  | 'false'
  | 'approved'
  | 'rejected'
  | 'limit'
  | 'answered'
  | 'timeout'
  | 'default'
export type EdgeWhen = FixedExit | (string & {})

export const FIXED_EXITS: readonly FixedExit[] = [
  'true',
  'false',
  'approved',
  'rejected',
  'limit',
  'answered',
  'timeout',
  'default',
]

export type TextSegment = { text: string }
export type RefSegment = { ref: { node: string; path: string; previous?: boolean } }
export type TemplateSegment = TextSegment | RefSegment

export type ClauseOp = 'eq' | 'ne' | 'gt' | 'gte' | 'lt' | 'lte' | 'contains' | 'exists'

export interface Clause {
  source: string
  path: string
  op: ClauseOp
  value?: string | number | boolean | null
}

export interface Condition {
  all?: Clause[] | null
  any?: Clause[] | null
}

interface NodeBase {
  id: string
  label?: string | null
}

export type WorkflowNode =
  | (NodeBase & { type: 'start' })
  | (NodeBase & {
      type: 'agent'
      agent_id: string
      prompt: TemplateSegment[]
      output_schema: Record<string, unknown>
    })
  | (NodeBase & {
      type: 'decision_bool'
      evaluator?: 'rule' | 'llm'
      condition?: Condition | null
      question?: TemplateSegment[] | null
      repeat?: { max_rounds: number } | null
    })
  | (NodeBase & {
      type: 'approval'
      title: TemplateSegment[]
      body?: TemplateSegment[]
      timeout_minutes?: number | null
      approver?: WorkflowApprover | null
    })
  | (NodeBase & {
      type: 'transform'
      template?: TemplateSegment[]
      fields?: Record<string, TemplateSegment[]>
    })
  | (NodeBase & { type: 'output'; fields: Record<string, TemplateSegment[]> })
  | (NodeBase & { type: 'fail'; reason?: string })
  | (NodeBase & {
      type: 'switch'
      source: string
      path: string
      cases: SwitchCase[]
    })
  | (NodeBase & { type: 'llm'; prompt: TemplateSegment[]; output_schema: Record<string, unknown> })
  | (NodeBase & { type: 'ask'; question: TemplateSegment[]; timeout_minutes?: number | null })
  | (NodeBase & { type: 'notify'; title: TemplateSegment[]; body?: TemplateSegment[] })
  | (NodeBase & {
      type: 'for_each'
      source: string
      path: string
      agent_id: string
      prompt: TemplateSegment[]
      output_schema: Record<string, unknown>
      max_items?: number
    })
  | (NodeBase & { type: 'parallel'; branches: ParallelBranch[] })
  | (NodeBase & {
      type: 'tool'
      tool: WorkflowToolName
      args?: Record<string, TemplateSegment[]>
    })

export type WorkflowApprover =
  | { kind: 'runner' | 'owner'; user_id?: null }
  | { kind: 'user'; user_id: string }

export interface SwitchCase {
  name: string
  value: string | number | boolean
}

export interface ParallelBranch {
  name: string
  agent_id: string
  prompt: TemplateSegment[]
  output_schema: Record<string, unknown>
}

export type WorkflowToolName = 'web_search' | 'web_scraper' | 'current_datetime'

export const TOOL_ARGS: Record<WorkflowToolName, readonly string[]> = {
  web_search: ['query'],
  web_scraper: ['url'],
  current_datetime: [],
}

export const MAX_FOR_EACH = 20
export const MAX_PARALLEL = 5
export const MAX_CASES = 10

export interface WorkflowEdge {
  from: string
  to: string
  when?: EdgeWhen | null
}

export interface WorkflowInput {
  name: string
  type: 'string' | 'number' | 'integer' | 'boolean' | 'file'
  required: boolean
  label?: string | null
  max_length?: number | null
}

export interface WorkflowDefinition {
  schema_version: 'moldy.workflow.v1'
  inputs: WorkflowInput[]
  nodes: WorkflowNode[]
  edges: WorkflowEdge[]
}

export interface WorkflowSummary {
  id: string
  name: string
  description: string | null
  draft_revision: number
  published_version_no: number | null
  archived_at: string | null
  created_at: string
  updated_at: string
}

export interface WorkflowDetail extends WorkflowSummary {
  draft_definition: WorkflowDefinition
  my_permissions?: string[]
  is_owner?: boolean
}

export interface WorkflowIssue {
  code: string
  message: string
  node_id: string | null
}

export interface WorkflowIssues {
  draft_revision: number
  issues: WorkflowIssue[]
}

export interface WorkflowVersionSummary {
  version_no: number
  definition_hash: string
  published_by: string | null
  published_at: string
}

export interface WorkflowVersionDetail extends WorkflowVersionSummary {
  definition: WorkflowDefinition
  agent_pins: Record<string, { agent_id: string; fingerprint: string }>
}

export type WorkflowRunStatus =
  | 'queued'
  | 'running'
  | 'waiting'
  | 'unknown'
  | 'completed'
  | 'failed'
  | 'canceling'
  | 'canceled'

export interface WorkflowRunSummary {
  id: string
  workflow_id: string
  version_id: string
  version_no: number | null
  status: WorkflowRunStatus
  error_code: string | null
  error_message: string | null
  current_node: string | null
  created_at: string
  started_at: string | null
  finished_at: string | null
  parent_conversation_id?: string | null
  started_from?: WorkflowRunStart
}

export type WorkflowRunStart = 'manual' | 'chat_tool' | 'schedule' | 'webhook'

export interface WorkflowSchedule {
  id: string
  workflow_id: string
  name: string
  kind: 'interval' | 'cron' | 'once'
  config: { minutes?: number; expression?: string; at?: string }
  timezone: string
  inputs: Record<string, unknown>
  status: 'active' | 'paused'
  next_run_at: string | null
  last_run_at: string | null
  last_run_id: string | null
  failure_count: number
  last_error: string | null
  created_at: string
}

export type WorkflowScheduleInput = Pick<
  WorkflowSchedule,
  'name' | 'kind' | 'config' | 'timezone' | 'inputs'
>

export interface WorkflowWebhook {
  id: string
  workflow_id: string
  name: string
  public_id: string
  token_hint: string
  status: 'active' | 'disabled'
  last_used_at: string | null
  created_at: string
}

export interface WorkflowWebhookCreated extends WorkflowWebhook {
  token: string
}

export interface AgentWorkflowTool {
  workflow_id: string
  name: string
  description: string | null
  published_version_no: number | null
  usable: boolean
  broken_reason: string | null
}

export type WorkflowStepStatus =
  | 'queued'
  | 'running'
  | 'waiting'
  | 'completed'
  | 'failed'
  | 'unknown'
  | 'canceled'

export interface WorkflowStepRun {
  id: string
  position: number
  node_id: string
  node_type: WorkflowNodeType
  round: number
  status: WorkflowStepStatus
  branch: EdgeWhen | null
  output: Record<string, unknown> | null
  error_code: string | null
  error_message: string | null
  conversation_id: string | null
  started_at: string | null
  finished_at: string | null
  parent_step_id?: string | null
  branch_key?: string | null
}

export interface WorkflowRunDetail extends WorkflowRunSummary {
  parent_agent_id?: string | null
  input: Record<string, unknown>
  output: Record<string, unknown> | null
  steps: WorkflowStepRun[]
}

export interface WorkflowAgentUsage {
  id: string
  name: string
  published_version_no: number | null
  in_draft: boolean
  in_published: boolean
  drifted: boolean
}

export const RUN_TERMINAL: readonly WorkflowRunStatus[] = ['completed', 'failed', 'canceled']

export interface WorkflowAssistTurn {
  role: 'user' | 'assistant'
  text: string
}

export interface WorkflowAssistResponse {
  kind: 'question' | 'proposal' | 'failed'
  message: string
  plan: string[]
  definition: WorkflowDefinition | null
  issues: WorkflowIssue[]
  base_revision: number
}
