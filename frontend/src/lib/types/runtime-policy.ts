/**
 * Portable, versioned runtime metadata owned by an agent.
 *
 * This intentionally excludes resolved provenance and conversation snapshots:
 * those values belong to the server-side execution boundary and must never be
 * copied through agent settings, marketplace, or deployment payloads.
 */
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

/** A rule over the call's args: ``{all|any: [{source: 'args', path, op, value}]}``. */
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

/** The agent's tool approval settings (approval-modes-plan 3.3); unset keeps today's asks. */
export interface ToolApprovalPolicyV1 {
  paths?: Partial<Record<ToolApprovalPath, ToolApprovalMode>>
  tools?: Record<string, ToolApprovalToolV1>
}

/**
 * What the agent may reach on its own. The server stores only what differs from the
 * default: past conversations connected, requests to other conversations not.
 */
export interface ReferencePolicyV1 {
  past_conversations?: boolean
  conversation_messages?: boolean
}

/** How one connected subagent runs when the agent starts it in the background. */
export interface AsyncSubagentV1 {
  /** The agent is given the result; off leaves only a notification for the user. */
  notify_parent: boolean
  /** A follow-up sent while it works: taken at its next step, or stops it and starts over. */
  update_strategy: 'enqueue' | 'interrupt'
}

/** The connected subagents the agent may start in the background, by agent id. */
export interface AsyncSubagentsPolicyV1 {
  agents: Record<string, AsyncSubagentV1>
}

/** Whether this agent's conversations may take a goal; stored only when off. */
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
