export type ApprovalStatus = 'pending' | 'approved' | 'edited' | 'rejected' | 'expired' | 'canceled'
export type ApprovalSource =
  | 'chat'
  | 'room'
  | 'trigger'
  | 'api'
  | 'subagent'
  | 'workflow'
  | 'registration'
  | 'skill_intake'
export type ApprovalKind = 'tool' | 'business' | 'registration' | 'skill_intake_review'
export type ApprovalDecisionType = 'approve' | 'edit' | 'reject'

export interface ApprovalAction {
  cost_required?: boolean
  cost_preview?: unknown
  registered_tool?: boolean
  tool_label?: string
  account_label?: string
  destination?: string
  approval_reason?: string
  name: string
  args: unknown
  description: string | null
  allowed_decisions: string[]
}

export interface ApprovalView {
  id: string
  status: ApprovalStatus
  source: ApprovalSource
  agent_id: string | null
  agent_name: string
  kind: ApprovalKind
  conversation_id: string | null
  room_id?: string | null
  assignment_id?: string | null
  workflow_run_id: string | null
  trigger_id: string | null
  resource_type?: RegistrationResourceType | null
  resource_id?: string | null
  actions: ApprovalAction[]
  attempt: number
  policy_version: number | null
  channel: string | null
  reason: string | null
  created_at: string
  expires_at: string
  decided_at: string | null
}

export type RegistrationResourceType = 'mcp_server' | 'tool'
export type RegistrationState = 'approved' | 'pending' | 'rejected'

export interface RegistrationRequestView {
  id: string
  status: ApprovalStatus
  reason: string | null
  requested_at: string
  decided_at: string | null
}

export interface RegistrationStatus {
  state: RegistrationState
  can_request: boolean
  administrators_review_tools: boolean
  request: RegistrationRequestView | null
}

export interface ApprovalPage {
  items: ApprovalView[]
}

export interface InboxDecision {
  decision_digest?: string
  type: ApprovalDecisionType
  edited_action?: { args: Record<string, unknown> }
  message?: string
}

export type RunState = 'running' | 'waiting' | 'failed'

export interface RunStatusView {
  run_id: string
  state: RunState
  status: string
  agent_id: string | null
  agent_name: string
  source: string | null
  mine: boolean
  conversation_id: string | null
  error_code: string | null
  created_at: string
  completed_at: string | null
}

export type StopScope = 'agent' | 'user' | 'mcp_server' | 'tool'

export interface EmergencyStopState {
  block_received: boolean
  new_calls_blocked: boolean
  runs_cancel_requested: number
  runs_cancel_confirmed: number
  schedules_paused: number
  deployments_disabled: number
  approvals_canceled: number
  external_side_effects: 'unknown'
}

export interface EmergencyStopView {
  id: string
  scope_type: StopScope
  scope_id: string
  resource_key?: string | null
  scope_name: string
  status: 'active' | 'released'
  reason: string
  stopped_by: string | null
  stopped_at: string
  released_by: string | null
  released_at: string | null
  release_reason: string | null
  state: EmergencyStopState
}
