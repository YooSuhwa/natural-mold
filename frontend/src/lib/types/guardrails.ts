import type { ToolApprovalRule } from './runtime-policy'

export type GuardrailPolicyMode = 'off' | 'open' | 'default' | 'enforced'
export type ConversationGateMode = 'off' | 'observe' | 'enforce'
export type ConversationGateEntityAction = 'observe' | 'redact' | 'block'

export interface ConversationGatePreferences {
  web_mode: ConversationGateMode
  prohibit_original: boolean
  on_detection: 'redact' | 'block'
  required_detector: 'common' | 'kr_model'
  entity_actions: Record<string, ConversationGateEntityAction>
  output_hold: 'progressive' | 'complete'
  display_restriction: 'none' | 'protected'
}

export interface GateReviewItem {
  updated_at: string
  audit_event_id: string
  message_id: string
  entity: string
  count: number
  correct: boolean | null
}

export interface GateReviewBody {
  audit_event_id: string
  entity: string
  correct: boolean
}

export interface GateSummary {
  days: number
  confirmed_count: number
  incorrect_count: number
  false_positive_rate: number | null
  can_enforce: boolean
  review_required: boolean
  items: Array<{
    date: string
    entity: string
    inputs: number
    outputs: number
    confirmed_count: number
    incorrect_count: number
    false_positive_rate: number | null
  }>
}

export type ConversationGateSurface =
  | 'web_ingress'
  | 'web_output'
  | 'room_ingress'
  | 'room_output'
  | 'other_web'
  | 'slack_dm'
  | 'slack_channel'
  | 'agent_api'

export interface ConversationGateSettings {
  configured: ConversationGatePreferences
  effective: Record<
    ConversationGateSurface,
    ConversationGateMode | 'not_applied' | 'pending' | 'paused'
  >
  policy_version: string
  updated_at: string
  required_detector_ready: boolean | null
  supported_entities: string[]
}

export interface ConversationGatePreviewResult {
  decision: 'allowed' | 'observed' | 'redacted' | 'blocked' | 'paused' | 'not_applied'
  text: string | null
}

export interface ConversationGatePreview {
  sample: string
  paths: Record<
    'web_ingress' | 'web_output' | 'slack_dm' | 'slack_channel',
    { before: ConversationGatePreviewResult; after: ConversationGatePreviewResult }
  >
}

export type GuardrailStage = 'input' | 'llm_send' | 'tool_args' | 'tool_result' | 'output'
export type GuardrailAction =
  | 'block'
  | 'approval'
  | 'redact'
  | 'hash'
  | 'pseudonymize'
  | 'mask'
  | 'warn'
export type GuardrailPseudonymStyle = 'tag' | 'natural'
export type GuardrailTemplateStatus = 'draft' | 'published' | 'archived'
export type ToolRiskLevel =
  | 'read_only'
  | 'write_internal'
  | 'external_mutation'
  | 'code_execution'
  | 'unknown'
export type ToolRiskAction = 'allow' | 'approval' | 'approval_relaxable' | 'block'
export type ToolRiskActions = Record<ToolRiskLevel, ToolRiskAction>

export interface GuardrailRule {
  id: string
  packs: string[]
  stages: GuardrailStage[]
  action: GuardrailAction
  entities: string[] | null
  restore_for_tools: boolean
  pseudonym_style: GuardrailPseudonymStyle
}

export interface GuardrailTemplateChoice {
  replace_warning_history?: boolean
  ref: string
  name: string
  kind: 'builtin' | 'company'
  version: number
  rules: GuardrailRule[]
}

export interface GuardrailPolicy {
  mode: GuardrailPolicyMode
  default_template: string | null
  locked_rules: string[]
  tool_risk: ToolRiskActions
  always_ask_tools?: string[]
  saved: boolean
  templates: GuardrailTemplateChoice[]
  updated_at: string
}

export interface GuardrailPolicyUpdate {
  mode: GuardrailPolicyMode
  default_template: string | null
  locked_rules: string[]
  tool_risk?: ToolRiskActions
  always_ask_tools?: string[]
}

export interface GuardrailTemplate {
  replace_warning_history?: boolean
  id: string
  ref: string
  name: string
  description: string
  status: GuardrailTemplateStatus
  draft_rules: GuardrailRule[]
  published_version: number | null
  updated_at: string
}

export interface GuardrailTemplateVersion {
  replace_warning_history?: boolean
  version: number
  rules: GuardrailRule[]
  published_at: string
  published_by: string | null
}

export interface GuardrailTemplateCreate {
  replace_warning_history?: boolean
  name: string
  description?: string
  copy_from: string
}

export interface GuardrailTemplateUpdate {
  replace_warning_history?: boolean
  name?: string
  description?: string
  rules?: GuardrailRule[]
}

export type AgentGuardrailMode = 'inherit' | 'template' | 'off'

export interface GuardrailRuleOverride {
  enabled: boolean
  action: GuardrailAction | null
}

export interface AgentGuardrails {
  mode: AgentGuardrailMode
  template_ref: string | null
  rule_overrides: Record<string, GuardrailRuleOverride>
  policy_mode: GuardrailPolicyMode
  policy_default_template: string | null
  locked_rules: string[]
  tool_risk: ToolRiskActions
  effective: GuardrailTemplateChoice | null
  templates: GuardrailTemplateChoice[]
}

export interface AgentGuardrailsUpdate {
  mode: AgentGuardrailMode
  template_ref: string | null
  rule_overrides: Record<string, GuardrailRuleOverride>
}

export type ToolPolicyMode = 'always' | 'when' | 'never'

export interface ToolTier {
  tierVersion?: string | null
  base_tier?: number | null
  risk_tier?: number | null
  effective_tier?: number | null
  tool_fingerprint?: string | null
  tier_editable?: boolean
}

export interface ToolTierUpdate {
  risk_tier: number | null
  tool_fingerprint: string
}

export interface ToolPolicyUpdate {
  max_calls_per_minute?: number | null
  preapprove_tier3?: boolean
  tool_fingerprint?: string
  enabled: boolean | null
  default_mode: ToolPolicyMode | null
  allowed_modes: ToolPolicyMode[] | null
  rule: ToolApprovalRule | null
}

export interface ToolPolicy extends ToolPolicyUpdate {
  preapproval_stale?: boolean
  resource_key: string
  resource_name: string
  updated_at: string
}

export interface ToolPolicyWarning {
  code: 'risky_without_asking'
  risk_level?: string | null
}

export interface ToolPolicySaved {
  policy: ToolPolicy | null
  warnings: ToolPolicyWarning[]
}

export interface ToolPolicyTarget extends ToolTier {
  key: string
  name: string
  kind: 'mcp_server' | 'mcp_tool' | 'provider' | 'tool' | 'builtin' | 'skill' | 'agent'
  server_key?: string | null
  source?: string | null
  risk_level?: string | null
}

export type RegistrationKind = 'mcp_server' | 'tool' | 'skill' | 'agent'

export interface RegistrationRule {
  who: 'members' | 'granted'
  review: 'off' | 'on'
  member_sharing: 'shareable' | 'private'
}

export interface RegistrationRuleView extends RegistrationRule {
  reviewable: boolean
}

export interface RegistrationSettings {
  kinds: Record<RegistrationKind, RegistrationRuleView>
  saved: boolean
  updated_at: string
}

export interface RegistrationSettingsUpdate {
  kinds: Partial<Record<RegistrationKind, RegistrationRule>>
}

export interface ToolPolicyImpactAgent {
  id: string
  name: string
  tool_key: string
  tool_name: string
  mode: ToolPolicyMode
  reason: 'disabled' | 'mode_not_allowed'
}

export interface ToolPolicyImpact {
  agents: ToolPolicyImpactAgent[]
  total: number
  warnings: ToolPolicyWarning[]
}
