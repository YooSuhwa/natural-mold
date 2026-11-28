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
}

export interface FeatureRow extends SettingState {
  /** What this layer saved; `null` follows the layer above. */
  stored: boolean | null
  /** What this layer says by itself: its saved value, else what it follows. */
  own: boolean
  allowed_above: boolean
}

export interface FeatureChange {
  key: string
  before: boolean | null
  after: boolean | null
  actor_email: string | null
  at: string
}

export interface FeatureSettingsView {
  features: FeatureRow[]
  history: FeatureChange[]
  updated_at: string
}
