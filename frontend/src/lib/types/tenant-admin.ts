import type { ModelLiveState } from './health'
import type { RegistrationPolicy, TenantOverview } from './organization'
import type { ModelKind } from './model'

export type TenantAccess = TenantOverview['access']

export interface TenantOverviewDetail extends TenantOverview {
  active_member_count?: number
  organization_count?: number
  active_admin_count?: number
}

export type TenantPublishPolicy = 'disabled' | 'open' | 'approval'

export interface RetentionPreview {
  conversations: number
  agents: number
  removed_member_conversations: number
  removed_member_memories: number
  audit_events: number
  guardrail_events?: number
}

export type ModelRefusalRetryMode = 'off' | 'same_provider' | 'allowed_providers'

export interface ModelRefusalRetry {
  mode: ModelRefusalRetryMode
  providers: string[]
}

export type CompanyCapabilitySetting = 'enabled' | 'opt_in' | 'disabled'

export interface CompanyExecutionSettings {
  timezone: string
  schedules_max_per_user: number | null
  registration_policy: RegistrationPolicy | null
  runtime: {
    skill_approvals?: 'legacy' | 'verified'
    artifact_write: CompanyCapabilitySetting
    todo: CompanyCapabilitySetting
  }
}

export interface TenantPolicies {
  execution?: CompanyExecutionSettings
  marketplace_tenant_publish: TenantPublishPolicy
  audit_retention_days: number
  model_refusal_retry: ModelRefusalRetry
  updated_at: string
  preview?: RetentionPreview | null
}

export interface TenantPoliciesUpdate {
  execution?: CompanyExecutionSettings
  marketplace_tenant_publish: TenantPublishPolicy
  audit_retention_days?: number | null
  model_refusal_retry?: ModelRefusalRetry
  confirm?: boolean
}

export interface PublicationRequestItem {
  item_id: string
  name: string
  description: string | null
  resource_type: string
  organization: { id: string; name: string }
  publisher: { id: string | null; name: string | null }
  requested_at: string | null
  credential_types: string[]
}

export interface TenantPage<Item> {
  items: Item[]
  next_cursor: string | null
  has_more: boolean
}

export type TenantRole = 'admin' | 'auditor'
export type TenantMemberStatus = 'active' | 'suspended' | 'removed'

export interface TenantMember {
  user_id: string
  display_name: string
  email: string
  status: TenantMemberStatus
  roles: TenantRole[]
  created_at: string
}

export type TenantInvitationStatus = 'pending' | 'accepted' | 'revoked' | 'expired'

export interface TenantInvitation {
  id: string
  email: string
  role: TenantRole | null
  expires_at: string
  created_at: string
  status: TenantInvitationStatus
}

export interface TenantInvitationCreated extends TenantInvitation {
  token: string | null
}

export interface TenantInvitationCreate {
  email: string
  roles: TenantRole[]
}

export type CatalogSource = 'platform' | 'company'

interface TenantModelLifecycle {
  version?: string
  cost_per_cache_read_token?: number | null
  cost_per_cache_write_token?: number | null
  retires_on?: string | null
  successor_model_id?: string | null
}

export interface TenantModel extends TenantModelLifecycle {
  id: string
  source: CatalogSource
  provider: string
  model_name: string
  display_name: string
  kind: ModelKind
  embedding_dimensions: number | null
  base_url: string | null
  is_default: boolean
  is_visible: boolean
  default_credential_id: string | null
  company_enabled: boolean
  requires_company_key: boolean
  allowed_org_ids: string[] | null
}

export interface PromptCacheSetting {
  org_ids: string[]
  source: 'company' | 'installation'
  updated_at: string
}

export interface TenantModelList {
  prompt_cache: PromptCacheSetting
  items: TenantModel[]
  allow_system_models: boolean
}

export interface TenantModelRouteInput {
  provider: string
  model_name: string
  credential_id: string
  base_url: string | null
  enabled: boolean
  priority: number
}

export interface TenantModelRoute extends TenantModelRouteInput, ModelLiveState {
  id: string
  row_version: number
}

export interface TenantModelRoutes {
  items: TenantModelRoute[]
  updated_at: string
  health: ModelLiveState
  health_version: string
}

export interface TenantModelCreate {
  provider: string
  model_name: string
  display_name: string
  kind?: ModelKind
  embedding_dimensions?: number | null
  base_url?: string | null
  default_credential_id?: string | null
  allowed_org_ids: string[]
}

export interface TenantModelUpdate extends TenantModelLifecycle {
  display_name?: string
  kind?: ModelKind
  embedding_dimensions?: number | null
  base_url?: string | null
  default_credential_id?: string | null
  allowed_org_ids?: string[] | null
}

export interface TenantCredential {
  expires_on?: string | null
  id: string
  definition_key: string
  name: string
  field_keys: string[]
  status: string
  allowed_org_ids: string[]
  created_at: string
  updated_at: string
}

export interface TenantCredentialCreate {
  expires_on?: string | null
  definition_key: string
  name: string
  data: Record<string, unknown>
  allowed_org_ids: string[]
}

export interface TenantCredentialUpdate {
  expires_on?: string | null
  name?: string
  data?: Record<string, unknown>
  status?: 'active' | 'disabled'
  allowed_org_ids?: string[]
}

export type CatalogKind = 'model' | 'tool' | 'skill' | 'mcp_server'

export interface TenantCatalogItem {
  type: CatalogKind
  id: string
  name: string
  source: CatalogSource
  platform_available: boolean
  company_enabled: boolean
}

export type RoutingMode = 'off' | 'observe' | 'on'
export type RoutingTier = 'light' | 'standard' | 'strong'

export interface RoutingSettings {
  mode: RoutingMode
  light_model_id: string | null
  heavy_model_id: string | null
  classifier_model_id: string | null
  org_ids: string[] | null
}

export interface ModelRoutingView extends RoutingSettings {
  models: { id: string; name: string; provider: string; org_ids: string[] }[]
  organizations: { id: string; name: string }[]
  version: number
  updated_at: string
}

export interface ModelRoutingSummary {
  runs: number
  priced_runs: number
  by_tier: { tier: RoutingTier; runs: number; reason: string }[]
  saved_usd: number
  classifier_usd: number
}

export interface TenantCatalogPolicy {
  items: TenantCatalogItem[]
  allow_system_models: boolean
  updated_at: string
}

export interface CatalogOverride {
  type: CatalogKind
  id: string
  enabled: boolean
}

export type SystemLlmRole = 'text_primary' | 'text_fallback' | 'image'

export interface TenantLlmSetting {
  role: SystemLlmRole
  inherits: boolean
  credential_id: string | null
  credential_name: string | null
  provider: string | null
  model_name: string | null
  configured: boolean
}

export interface TenantLlmSettings {
  items: TenantLlmSetting[]
  allow_system_models: boolean
}

export interface TenantLlmSettingUpdate {
  role: SystemLlmRole
  credential_id: string | null
  model_name: string | null
}

export interface CompanySearchChoice {
  mode: 'disabled' | 'bound'
  credential_id: string | null
  unit_price: { amount: string; currency: 'USD' } | null
}
export interface CompanySearchView extends Omit<CompanySearchChoice, 'mode'> {
  mode: CompanySearchChoice['mode'] | null
  configured: boolean
  reason: string | null
  designated_org_count: number
  updated_at: string
}
export interface ProbeResult {
  outcome: 'success' | 'failed' | 'unknown'
  latency_ms: number | null
  tested_at: string
}
