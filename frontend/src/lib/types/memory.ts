export type MemoryScope = 'user' | 'agent'
export type MemoryScopeFilter = 'all' | MemoryScope
export type MemoryAllowedScopes = 'user' | 'agent' | 'both'
export type MemoryWritePolicy = 'off' | 'ask' | 'auto'
export type TriggerMemoryWritePolicy = 'off' | 'auto'
export type AgentMemoryPolicyOverride = 'inherit' | 'off' | 'ask' | 'auto'
export type AgentMemoryScopesOverride = 'inherit' | 'agent_only' | 'user_and_agent'
export type AgentTriggerMemoryPolicyOverride = 'inherit' | 'off' | 'auto'
export type MemoryRecordStatus = 'active' | 'superseded' | 'revoked' | 'deleted'
export type MemoryStatusFilter = 'active' | 'revoked' | 'review' | 'all'
export type MemoryKind =
  | 'fact'
  | 'preference'
  | 'commitment'
  | 'experience'
  | 'episode'
  | 'procedure'
export type MemoryOrigin =
  | 'user_stated'
  | 'agent_inferred'
  | 'legacy'
  | 'consolidation'
  | 'tool_derived'
export type MemorySensitivity = 'normal' | 'contact' | 'sensitive'
export type MemoryApprovalChannel = 'direct' | 'proposal' | 'auto_policy'
export type MemoryApprovalMode =
  | 'off'
  | 'read_only'
  | 'approve_all'
  | 'partial_auto'
  | 'auto_notify'
  | 'custom'
export type MemoryApprovalAxis = 'auto' | 'approve' | 'off'
export type MemoryTenantKind = 'company' | 'personal'
export type MemoryProposalStatus = 'pending' | 'approved' | 'rejected' | 'expired'
export type MemoryEventType =
  | 'memory_proposed'
  | 'memory_saved'
  | 'memory_rejected'
  | 'memory_deleted'

export interface UserMemorySettings {
  memory_enabled: boolean
  memory_read_enabled: boolean
  memory_write_policy: MemoryWritePolicy
  allowed_scopes: MemoryAllowedScopes
  trigger_memory_write_policy: TriggerMemoryWritePolicy
  approval_mode: MemoryApprovalMode | null
  approval_axes: MemoryApprovalAxes | null
  consolidation_enabled: boolean
}

export interface MemoryApprovalAxes {
  records: MemoryApprovalAxis
  profile: MemoryApprovalAxis
  consolidation: MemoryApprovalAxis
}

export interface UserMemorySettingsUpdate {
  memory_enabled?: boolean
  memory_read_enabled?: boolean
  memory_write_policy?: MemoryWritePolicy
  allowed_scopes?: MemoryAllowedScopes
  trigger_memory_write_policy?: TriggerMemoryWritePolicy
  approval_mode?: MemoryApprovalMode
  approval_axes?: MemoryApprovalAxes | null
  consolidation_enabled?: boolean
}

export interface MemoryPolicy {
  tenant_kind: MemoryTenantKind
  effective_mode: MemoryApprovalMode
  axes: MemoryApprovalAxes
  allowed_modes: MemoryApprovalMode[]
  default_mode: MemoryApprovalMode
  consolidation_enabled: boolean
  tenant_consolidation_enabled: boolean
}

export type CompanyRecordsCeiling = 'auto' | 'approve' | 'off'

export interface AgentMemorySettings {
  memory_policy_override: AgentMemoryPolicyOverride
  memory_scopes_override: AgentMemoryScopesOverride
  trigger_memory_policy_override: AgentTriggerMemoryPolicyOverride
  company_records_ceiling: CompanyRecordsCeiling
}

export type AgentMemorySettingsUpdate = Partial<
  Omit<AgentMemorySettings, 'company_records_ceiling'>
>

export interface AgentMemo {
  agent_id: string
  content: string
  enabled: boolean
  revision: string
}

export interface AgentMemoProposal {
  id: string
  content: string
  reason: string | null
  flags?: Record<string, boolean>
}

export type AgentMemoDecision = 'approve' | 'reject'

export interface MemoryRecord {
  id: string
  user_id: string
  agent_id: string | null
  scope: MemoryScope
  content: string
  reason: string | null
  store_path: string
  source_conversation_id: string | null
  source_message_id: string | null
  source_run_id: string | null
  status: MemoryRecordStatus
  created_at: string
  updated_at: string
  deleted_at: string | null
  kind: MemoryKind
  subject: 'self' | 'other'
  subject_label: string | null
  topic: string | null
  title: string | null
  pinned: boolean
  origin: MemoryOrigin
  sensitivity: MemorySensitivity
  importance: number
  occurred_start: string | null
  occurred_end: string | null
  valid_until: string | null
  approved_by: string | null
  approved_at: string | null
  approval_channel: MemoryApprovalChannel | null
  revoked_at: string | null
  revoke_reason: string | null
  recall_count: number
  flags: Record<string, unknown>
}

export interface MemoryRevision {
  id: string
  action: string
  actor_user_id: string | null
  run_path: string | null
  before_content: string | null
  after_content: string | null
  reason: string | null
  created_at: string
}

export type MemoryScopeSelection = 'all' | MemoryScope

export interface MemoryScopeQuery {
  scope: MemoryScopeSelection
  agentId?: string | null
}

export interface MemoryScopeCount {
  count: number
}

export interface MemoryScopeDelete {
  scope: MemoryScopeSelection
  agent_id?: string | null
  confirm_count: number
}

export interface MemoryDeletionReceipt {
  deleted: number
  revisions_removed: number
  proposals_cleared: number
  derived_marked: number
  kept_elsewhere: string[]
}

export type MemoryExportFormat = 'json' | 'markdown'

export type MemoryActivityAction =
  | 'memory.record_create'
  | 'memory.record_update'
  | 'memory.record_delete'
  | 'memory.record_delete_bulk'
  | 'memory.record_revoke'
  | 'memory.record_restore'
  | 'memory.proposal_create'
  | 'memory.proposal_approve'
  | 'memory.proposal_reject'
  | 'memory.export'
  | 'memory.consolidation_run'
  | 'memory.tenant_policy_update'

export interface MemoryActivity {
  id: string
  action: string
  target_type: string
  target_id: string | null
  created_at: string
  metadata: Record<string, unknown>
}

export interface MemoryRecordCreate {
  scope: MemoryScope
  content: string
  reason?: string | null
  agent_id?: string | null
  source_conversation_id?: string | null
  source_message_id?: string | null
  source_run_id?: string | null
}

export interface MemoryRecordUpdate {
  content?: string
  reason?: string | null
}

export interface MemoryProposal {
  id: string
  user_id: string
  agent_id: string | null
  conversation_id: string | null
  source_run_id: string | null
  scope: MemoryScope
  content: string
  reason: string | null
  status: MemoryProposalStatus
  created_at: string
  resolved_at: string | null
  kind: MemoryKind
  subject: 'self' | 'other'
  topic: string | null
  origin: MemoryOrigin
  sensitivity: MemorySensitivity
  flags: Record<string, unknown>
  action: MemoryProposalAction
  record_id: string | null
  target_record_id: string | null
  source_ids: string[] | null
  profile_change: MemoryProfileChange | null
  sources: MemoryProposalSource[]
  bulk_block: MemoryProposalBulkBlock | null
}

export type MemoryProposalAction =
  | 'create'
  | 'update'
  | 'supersede'
  | 'merge'
  | 'pin'
  | 'expire'
  | 'revoke'
  | 'profile'

export type MemoryProposalBulkBlock =
  | 'contradiction'
  | 'marked'
  | 'replaces_confirmed'
  | 'not_pending'

export interface MemoryProposalSource {
  id: string
  content: string
  status: string
  kind: string
  provenance: 'confirmed' | 'agent' | 'outside' | 'legacy'
}

export interface MemoryProfileChange {
  op: 'add' | 'remove' | 'replace_section'
  kind: MemoryProfileKind
  agent_id: string | null
  line_id?: string | null
  text?: string
  sources?: string[]
  trigger_id?: string
  recent?: string[]
  tips?: string[]
}

export interface MemoryBulkApproveSkip {
  id: string
  reason: string
}

export interface MemoryBulkApproveResult {
  approved: string[]
  skipped: MemoryBulkApproveSkip[]
}

export interface MemoryTenantPolicyValues {
  default_mode: MemoryApprovalMode
  allowed_modes: MemoryApprovalMode[]
  consolidation_enabled: boolean
  channel_personal_memory: boolean
  contacts_allowed: boolean
  shared_memo_proposals: boolean
}

export interface MemoryTenantPolicy {
  tenant_kind: MemoryTenantKind
  values: MemoryTenantPolicyValues
  defaults: MemoryTenantPolicyValues
  can_manage: boolean
}

export type MemoryProposalStatusFilter = 'pending' | 'approved' | 'rejected' | 'all'

export interface MemoryProposalCreate {
  scope: MemoryScope
  content: string
  reason?: string | null
  agent_id?: string | null
  conversation_id?: string | null
  source_run_id?: string | null
}

export interface MemoryProposalEditApprove {
  content: string
  reason?: string | null
}

export interface MemoryProposalApproval {
  proposal: MemoryProposal
  memory: MemoryRecord | null
}

export interface MemoryEventPayload {
  id?: string
  scope: MemoryScope
  content: string
  reason?: string | null
  policy?: MemoryWritePolicy | TriggerMemoryWritePolicy
  agent_id?: string | null
  conversation_id?: string | null
  source_run_id?: string | null
}

export type MemoryProfileKind = 'user_profile' | 'work_memo' | 'trigger_memo'
export type MemoryProfileLineOrigin = 'user' | 'pinned' | 'consolidation' | 'schedule'
export type MemoryProfileSection = 'recent' | 'basics' | 'tips'
export const MEMORY_PROFILE_SECTIONS: readonly MemoryProfileSection[] = ['recent', 'basics', 'tips']

export interface MemoryProfileLine {
  id: string
  text: string
  origin: MemoryProfileLineOrigin
  sources: string[]
  readable: boolean
  section?: MemoryProfileSection | null
}

export interface MemoryProfile {
  kind: MemoryProfileKind
  agent_id: string | null
  trigger_id?: string | null
  lines: MemoryProfileLine[]
  tokens: number
  budget_tokens: number
  version: number
}

export interface MemoryProfiles {
  user_profile: MemoryProfile
  work_memo: MemoryProfile | null
  trigger_memo?: MemoryProfile | null
}

export interface MemoryProfileLineInput {
  id?: string | null
  text: string
  section?: MemoryProfileSection | null
}

export interface MemoryProfileUpdate {
  agent_id?: string | null
  trigger_id?: string | null
  lines: MemoryProfileLineInput[]
  version?: number
}

export interface MemoryRecallPreviewRequest {
  message: string
  agent_id?: string | null
  previous?: string[]
}

export type MemoryRecallMode = 'fresh' | 'skipped' | 'reference'
export type MemoryRecallVector = 'on' | 'unmeasured' | 'off'

export interface MemoryRecallPreviewItem {
  id: string
  scope: string
  kind: string
  content: string
  keyword: number
  cosine: number | null
  search: number
  final: number
  included: boolean
  left_out: 'budget' | 'scope_cap' | null
}

export interface MemoryRecallPreview {
  mode: MemoryRecallMode
  analyzer: string
  vector: MemoryRecallVector
  profile_lines: string[]
  items: MemoryRecallPreviewItem[]
  tokens: number
  budget_tokens: number
}

export interface MemoryVectorModel {
  id: string
  display_name: string
  model_name: string
  provider: string
  dimensions: number
  source: 'platform' | 'company'
}

export type MemoryVectorRecallMode = 'off' | 'shadow' | 'serve'

export interface MemoryVectorStatus {
  model: MemoryVectorModel | null
  candidates: MemoryVectorModel[]
  total: number
  embedded: number
  other_vectors: number
  job_state: string | null
  job_progress: number | null
  floor_measured: boolean
  quality_floor: number | null
  recall_mode: MemoryVectorRecallMode
  can_manage: boolean
}

export interface MemoryVectorUpdate {
  expected_org_id?: string
  model_id: string | null
  confirm_count: number
  drop_vectors?: boolean
  recall_mode?: MemoryVectorRecallMode
}
