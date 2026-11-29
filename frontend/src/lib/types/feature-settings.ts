/** Mirrors `backend/app/schemas/feature_settings.py`. */
export type SettingLayer = 'operator' | 'company' | 'organization' | 'user'
export type SettingValue = boolean | string

export interface SettingState {
  key: string
  value: SettingValue
  /** The layer whose value decided it. */
  source: SettingLayer | 'default'
  /** For a feature that is off: the layer that turned it off. */
  blocked_by: SettingLayer | null
  /** `operator_stop` | `<layer>_off` | `requires:<key>` */
  reason: string | null
}

export interface MySetting extends SettingState {
  choices: SettingValue[]
  editable: boolean
}

export interface MySettings {
  settings: MySetting[]
  /** Whether this installation accepts new agent inbox entries. Older servers omit it. */
  inbox_agent_sources_enabled?: boolean
}

export interface FeatureRow extends SettingState {
  /** What this layer saved; `null` follows the layer above. */
  stored: boolean | null
  /** What this layer says by itself: its saved value, else what it follows. */
  own: boolean
  allowed_above: boolean
}

/** A value picked from a list (a count, a number of minutes) at this layer. */
export interface LimitRow extends SettingState {
  /** What this layer saved; `null` follows the layer above. */
  stored: string | null
  choices: string[]
}

export interface FeatureChange {
  key: string
  before: SettingValue | null
  after: SettingValue | null
  actor_email: string | null
  at: string
}

export interface FeatureSettingsView {
  features: FeatureRow[]
  /** Absent from a server that has no limits yet. */
  limits?: LimitRow[]
  history: FeatureChange[]
  updated_at: string
}
