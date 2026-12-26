export type ExperienceMemoryDays = number | null | 'default'

export interface OrgRetention {
  conversation_days: number | null
  archive_days: number
  agent_trash_days: number
  removed_member_days: number
  experience_memory_days: ExperienceMemoryDays
}

export interface OrgRetentionView extends OrgRetention {
  archive_writes_available: boolean
  updated_at: string
}

export interface OrgRetentionUpdate extends OrgRetention {
  confirm?: boolean
}

export interface RetentionPreview {
  conversations: number
  agents: number
  removed_member_conversations: number
  removed_member_memories: number
  audit_events: number
  expired_memories: number
}

export interface OrgRetentionWrite {
  saved: boolean
  preview: RetentionPreview | null
  policy: OrgRetentionView
}

export type ResearchSearchProvider = 'tavily' | 'searxng'
export interface ResearchSearchPolicy {
  providers: ResearchSearchProvider[]
  searxng_endpoint: string | null
  monthly_attempt_limit: number
}

export interface ResearchSearchPolicyView {
  policy: ResearchSearchPolicy | null
  updated_at: string
}

export type LimitScope = 'tenant' | 'org' | 'user' | 'agent'

export interface UsageLimitView {
  weekly_spend_limit?: string | null
  weekly_effective_limit?: string | null
  weekly_used?: string | null
  weekly_held?: string | null
  held?: string
  weekly_remaining?: string | null
  weekly_resets_at?: string | null
  default_member_weekly_limit?: string | null
  member_default_cap?: string | null
  member_defaults?: { week: string | null; month: string | null }
  weekly_limits_writable?: boolean
  scope: LimitScope
  id: string
  org_id: string | null
  monthly_spend_limit: string | null
  effective_limit: string | null
  used: string
  remaining: string | null
  resets_at: string
  parent_limit: string | null
  allocated: string | null
  default_member_limit: string | null
  concurrent_run_limit?: number | null
  active_runs?: number | null
}

export type CatalogKind = 'model' | 'tool' | 'skill' | 'mcp_server'

export interface CatalogItemView {
  type: CatalogKind
  id: string
  name: string
  source: 'platform' | 'company'
  company_enabled: boolean
  organization_enabled: boolean
  enabled: boolean
}

export interface CatalogPolicyView {
  items: CatalogItemView[]
  updated_at: string
}

export interface CatalogOverride {
  type: CatalogKind
  id: string
  enabled: boolean
}

export interface CatalogImpactView {
  type: CatalogKind
  id: string
  affected_agents: number
  required_agents: number
}

export type InvitationRole = 'member' | 'builder' | 'admin' | 'auditor'
export type InvitationStatus = 'pending' | 'accepted' | 'revoked' | 'expired'

export interface InvitationView {
  id: string
  email: string
  role: InvitationRole
  group_ids: string[]
  expires_at: string
  created_at: string
  status: InvitationStatus
}

export interface InvitationCreated extends InvitationView {
  token: string | null
}

export interface InvitationCreate {
  email: string
  role?: InvitationRole | null
  group_ids?: string[]
}

export type MemberLimitChanges = { week?: string | null; month?: string | null }
export type VersionedUsageLimit = UsageLimitView & { version: string | null }

export interface WebPolicy {
  general_search_enabled: boolean
  fetch_enabled: boolean
  monthly_fetch_limit: number
  allowed_domains: string[]
  max_mode: 'standard' | 'extended' | 'deep'
}
export interface WebPolicyView {
  policy: WebPolicy
  updated_at: string
}
export interface ResearchReadiness {
  providers: Record<ResearchSearchProvider, { ready: boolean; reason: string | null }>
  remaining: number
  resets_at: string
}
