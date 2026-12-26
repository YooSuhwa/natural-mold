import type { JsonValue } from './json'

export type SkillEvaluationArm = 'with_skill' | 'without_skill'

export type SkillEvaluationReason = {
  readonly case_index: number
  readonly repeat_index: number
  readonly arm: SkillEvaluationArm
  readonly reason: string
}

export type SkillEvaluationRunStatus =
  | 'queued'
  | 'running'
  | 'grading'
  | 'completed'
  | 'failed'
  | 'cancelled'

export type SkillHealthState =
  | 'ready'
  | 'needs_evaluation'
  | 'needs_rerun'
  | 'needs_credentials'
  | 'evaluation_running'
  | 'evaluation_failed'
  | 'low_confidence'

export type SkillHealthSeverity = 'success' | 'info' | 'warning' | 'error' | 'neutral'

export type SkillHealthSummary = {
  readonly state: SkillHealthState
  readonly label: string
  readonly reason: string
  readonly severity: SkillHealthSeverity
}

export type EvaluationOptions = {
  version: 2
  baseline_comparison: boolean
  repeats: number
  trigger_only?: boolean
  trigger_enabled: boolean
  generate_cases?: boolean
  grader_model_id: string
  paid_consent?: boolean
  external_consent?: boolean
  quote_id?: string
  expires_at?: string
  budget_usd?: string
}
export type SkillEvaluationRunEstimate = {
  readonly quote_id?: string
  readonly expires_at?: string
  readonly maximum_usd?: string
  readonly max_model_calls?: number
  readonly provider?: string
  readonly revision_id?: string
  readonly case_count: number
  readonly model_call_count: number
  readonly estimated_seconds: number
  readonly timeout_seconds: number
  readonly call_timeout_seconds?: number | null
  readonly estimated_tokens_in?: number
  readonly estimated_tokens_out?: number
  readonly estimated_cost_usd: number
  readonly pricing_available?: boolean
  readonly runner_model?: string | null
  readonly uses_baseline_comparison: boolean
}

export type SkillEvaluationRunUsage = {
  readonly measured?: boolean
  readonly tokens_measured?: boolean
  readonly model_calls?: number
  readonly tokens_in?: number
  readonly tokens_out?: number
  readonly cost_usd?: number | null
}

export type SkillEvaluationVersionStats = {
  readonly skill_version?: string | null
  readonly content_hash?: string | null
  readonly run_count: number
  readonly latest_pass_rate?: number | null
  readonly avg_pass_rate?: number | null
  readonly latest_pass_rate_delta?: number | null
  readonly comparison_digest?: string | null
  readonly latest_measured: boolean
  readonly first_run_at: string
  readonly last_run_at: string
}

export type SkillCaseFeedbackVerdict = 'agree' | 'disagree'

export type SkillCaseFeedback = {
  readonly run_id: string
  readonly case_index: number
  readonly verdict: SkillCaseFeedbackVerdict
  readonly comment?: string | null
  readonly updated_at: string
}

export type SkillCaseFeedbackUpsert = {
  readonly case_index: number
  readonly verdict: SkillCaseFeedbackVerdict
  readonly comment?: string | null
}

export type SkillEvaluationRun = {
  readonly id: string
  readonly skill_id: string
  readonly evaluation_set_id: string
  readonly status: SkillEvaluationRunStatus
  readonly skill_version?: string | null
  readonly skill_content_hash?: string | null
  readonly runner_model?: string | null
  readonly summary?: Readonly<Record<string, JsonValue>> | null
  readonly benchmark?: Readonly<Record<string, JsonValue>> | null
  readonly usage?: SkillEvaluationRunUsage | null
  readonly case_results?: readonly JsonValue[] | null
  readonly error_message?: string | null
  readonly cancellation_requested_at?: string | null
  readonly cancellation_reason?: string | null
  readonly started_at?: string | null
  readonly completed_at?: string | null
  readonly created_at: string
  readonly updated_at: string
}

export type SkillLatestEvaluationSummary = {
  readonly status: SkillEvaluationRunStatus | 'missing' | 'stale' | 'partial' | 'passed'
  readonly latest_run_id?: string | null
  readonly evaluation_set_id?: string | null
  readonly pass_rate?: number | null
  readonly skill_content_hash?: string | null
  readonly created_at?: string | null
  readonly completed_at?: string | null
}

export type SkillEvaluationSet = {
  readonly id: string
  readonly skill_id: string
  readonly name: string
  readonly description?: string | null
  readonly source_kind: string
  readonly evals: readonly JsonValue[]
  readonly expectations_schema_version: number
  readonly latest_run?: SkillEvaluationRun | null
  readonly created_at: string
  readonly updated_at: string
}

export type SkillEvaluationSetCreate = {
  readonly name: string
  readonly description?: string | null
  readonly evals: readonly JsonValue[]
}

export type SkillEvaluationSetUpdate = {
  readonly name?: string | null
  readonly description?: string | null
  readonly evals?: readonly JsonValue[] | null
}

export type SkillEvaluationRunCancelRequest = {
  readonly reason?: string
}
