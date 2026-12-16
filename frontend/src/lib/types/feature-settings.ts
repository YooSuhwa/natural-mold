export type SettingLayer = 'operator' | 'company' | 'organization' | 'user'
export type SettingValue = boolean | string

export interface SettingState {
  key: string
  value: SettingValue
  source: SettingLayer | 'default'
  blocked_by: SettingLayer | null
  /** `operator_stop` | `<layer>_off` | `requires:<key>` */
  reason: string | null
}

export interface MySetting extends SettingState {
  choices: SettingValue[]
  editable: boolean
  stored?: SettingValue | null
}

export interface MySettings {
  settings: MySetting[]
  inbox_agent_sources_enabled?: boolean
  steer_attachments_enabled?: boolean
}

export interface FeatureRow extends SettingState {
  stored: boolean | null
  own: boolean
  allowed_above: boolean
}

export interface LimitRow extends SettingState {
  stored: string | null
  choices: string[]
  applies_to?: string[]
  active?: boolean
}

export interface FeatureChange {
  key: string
  before: SettingValue | null
  after: SettingValue | null
  actor_email: string | null
  at: string
}

export type WorkspaceReadinessCode =
  | 'ready'
  | 'personal_docker'
  | 'image_not_pinned'
  | 'no_evidence'
  | 'evidence_invalid'
  | 'profile_mismatch'
  | 'not_better'

export interface WorkspaceReadiness {
  readiness: WorkspaceReadinessCode
  approved_packages: number
}

export interface FeatureSettingsView {
  features: FeatureRow[]
  limits?: LimitRow[]
  history: FeatureChange[]
  updated_at: string
  workspace?: WorkspaceReadiness | null
}
