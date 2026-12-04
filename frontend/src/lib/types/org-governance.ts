/**
 * Organization governance screens (plan 13.14 S08–S11): retention, usage limits,
 * catalog policy and invitations. Mirrors `app/schemas/{retention,usage_limits,
 * org_catalog,org_invitations}.py`. Decimal amounts arrive as strings.
 */

/**
 * Experience-memory period (plan 15, Q5): days (30–3650), `null` = unlimited, or
 * `"default"` = the tenant kind's default (company 365 days, personal unlimited).
 */
export type ExperienceMemoryDays = number | null | 'default'

/** `GET /api/orgs/{org_id}/retention`. `conversation_days: null` = unlimited. */
export interface OrgRetention {
  conversation_days: number | null
  /** Applies to future pre-summary copies; zero disables new copies. */
  archive_days: number
  agent_trash_days: number
  removed_member_days: number
  /** PUT is a full replacement: always send it back or it resets to `"default"`. */
  experience_memory_days: ExperienceMemoryDays
}

export interface OrgRetentionView extends OrgRetention {
  archive_writes_available: boolean
  updated_at: string
}

export interface OrgRetentionUpdate extends OrgRetention {
  /** Shortening a period needs a second request with `confirm: true`. */
  confirm?: boolean
}

export interface RetentionPreview {
  conversations: number
  agents: number
  removed_member_conversations: number
  removed_member_memories: number
  audit_events: number
  /** Experience memories past their period and revoked memories past 30 days. */
  expired_memories: number
}

/** `saved: false` + `preview`: nothing changed, resend with `confirm: true`. */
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

/** Backend `UsageLimitView`; amounts are decimal strings. */
export interface UsageLimitView {
  weekly_spend_limit?: string | null
  weekly_effective_limit?: string | null
  weekly_used?: string | null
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
  /** Company scope only; older servers omit them. */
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

/** `token` is a one-time secret (null when an identical pending invite was reused). */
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
