export interface RuntimePolicyFilesystemV1 {
  mode: 'inspect' | 'artifact_write'
}

export interface RuntimePolicyTodoV1 {
  enabled: boolean
}

export type RuntimePolicySummarizationV1 =
  | { mode: 'auto' }
  | { mode: 'preset'; preset: 'balanced_context_v1' }

export type ToolApprovalMode = 'ask_all' | 'auto'
export type ToolApprovalPath = 'chat' | 'trigger' | 'workflow' | 'api'

export interface ToolApprovalRule {
  all?: ToolApprovalClause[]
  any?: ToolApprovalClause[]
}

export interface ToolApprovalClause {
  source: 'args'
  path: string
  op:
    | 'eq'
    | 'ne'
    | 'gt'
    | 'gte'
    | 'lt'
    | 'lte'
    | 'contains'
    | 'exists'
    | 'starts_with'
    | 'ends_with'
  value?: string | number | boolean | null
}

export interface ToolApprovalToolV1 {
  mode: 'always' | 'never' | 'when'
  rule?: ToolApprovalRule
}

export interface ToolApprovalPolicyV1 {
  paths?: Partial<Record<ToolApprovalPath, ToolApprovalMode>>
  tools?: Record<string, ToolApprovalToolV1>
}

export interface ReferencePolicyV1 {
  past_conversations?: boolean
  conversation_messages?: boolean
}

export interface AsyncSubagentV1 {
  notify_parent: boolean
  update_strategy: 'enqueue' | 'interrupt'
}

export interface AsyncSubagentsPolicyV1 {
  agents: Record<string, AsyncSubagentV1>
}

export interface GoalsPolicyV1 {
  enabled: boolean
}

export interface RuntimePolicyV1 {
  version: 1
  filesystem: RuntimePolicyFilesystemV1
  todo: RuntimePolicyTodoV1
  summarization: RuntimePolicySummarizationV1
  tool_approval?: ToolApprovalPolicyV1
  reference?: ReferencePolicyV1
  async_subagents?: AsyncSubagentsPolicyV1
  goals?: GoalsPolicyV1
}
