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
  /** What I saved; `null` follows the layers above. Older servers omit it. */
  stored?: SettingValue | null
}

export interface MySettings {
  settings: MySetting[]
  /** Whether this installation accepts new agent inbox entries. Older servers omit it. */
  inbox_agent_sources_enabled?: boolean
  /** Whether an instruction to the working run may carry attachments and references. Older servers omit it. */
  steer_attachments_enabled?: boolean
}

export interface FeatureRow extends SettingState {
  /** What this layer saved; `null` follows the layer above. */
  stored: boolean | null
  /** What this layer says by itself: its saved value, else what it follows. */
  own: boolean
  /**
   * `false`: this layer cannot turn it on now. The operator stopped it, a feature it
   * requires is off, or a layer above has it off.
   */
  allowed_above: boolean
}

/** A value picked from a list (a count, a number of minutes) at this layer. */
export interface LimitRow extends SettingState {
  /** What this layer saved; `null` follows the layer above. */
  stored: string | null
  choices: string[]
  /** The features the limit belongs to. Older servers omit it. */
  applies_to?: string[]
  /**
   * `false` while none of those features is on: the row then carries `requires:<key>` and
   * the layer that has it off. Older servers omit it, which means in use.
   */
  active?: boolean
}

export interface FeatureChange {
  key: string
  before: SettingValue | null
  after: SettingValue | null
  actor_email: string | null
  at: string
}

/** Why the installation's measurement does or does not let workspaces be reused (D2). */
export type WorkspaceReadinessCode =
  | 'ready'
  | 'image_not_pinned'
  | 'no_evidence'
  | 'evidence_invalid'
  | 'profile_mismatch'
  | 'not_better'

export interface WorkspaceReadiness {
  readiness: WorkspaceReadinessCode
  /** Skill packages the measurement covers; every other skill runs in a per-call environment. */
  approved_packages: number
}

export interface FeatureSettingsView {
  features: FeatureRow[]
  /** Absent from a server that has no limits yet. */
  limits?: LimitRow[]
  history: FeatureChange[]
  updated_at: string
  /** Only while the installation switch is on; off, the row's own note says so. */
  workspace?: WorkspaceReadiness | null
}
