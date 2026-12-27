import type { LosslessNumber } from 'lossless-json'

import type { JsonPrimitive, JsonValue } from './json'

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

export type SkillEvaluationKind = 'answer' | 'agent'
export type SkillEvaluationModelRole = 'text_primary' | 'text_fallback'

type SharedEvaluationOptions = {
  readonly version: 2
  readonly baseline_comparison: boolean
  readonly repeats: number
  readonly grader_model_id: SkillEvaluationModelRole
}

export type AnswerEvaluationOptions = SharedEvaluationOptions & {
  readonly kind?: 'answer'
  readonly trigger_only?: boolean
  readonly trigger_enabled: boolean
  readonly generate_cases?: boolean
}

export type AgentEvaluationOptions = SharedEvaluationOptions & {
  readonly kind: 'agent'
  readonly case_indexes: readonly number[]
  readonly runner_model_id?: SkillEvaluationModelRole
}

export type EvaluationOptions = AnswerEvaluationOptions | AgentEvaluationOptions

export type EvaluationRunRequest = {
  readonly paid_consent: true
  readonly external_consent: true
  readonly quote_id: string
  readonly expires_at: string
  readonly budget_usd: string
} & (AnswerEvaluationOptions | (AgentEvaluationOptions & { readonly command_consent: true }))

export type SkillAgentAvailability = {
  readonly available: boolean
  readonly reason_code: string | null
  readonly grader_model_id: SkillEvaluationModelRole
  readonly runner_model_id?: SkillEvaluationModelRole | null
}

type EvaluationSlotModel = {
  readonly provider: string
  readonly model_name: string
}

export type SkillEvaluationRunEstimate = {
  readonly kind?: SkillEvaluationKind
  readonly case_indexes?: readonly number[] | null
  readonly max_trials?: number | null
  readonly max_steps?: number | null
  readonly requires_command_consent?: boolean
  readonly trial_timeout_seconds?: number | null
  readonly slot_models?: {
    readonly agent: EvaluationSlotModel
    readonly grade?: EvaluationSlotModel | null
  } | null
  readonly quote_id?: string | null
  readonly rate_version?: string | null
  readonly expires_at?: string | null
  readonly maximum_usd?: string | null
  readonly max_model_calls?: number | null
  readonly provider?: string | null
  readonly revision_id?: string | null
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
  readonly measurement_state?: 'complete' | 'not_called' | 'partial' | 'unknown'
  readonly model_calls?: number | null
  readonly tokens_in?: number | null
  readonly tokens_out?: number | null
  readonly known_model_calls?: number
  readonly known_tokens_in?: number
  readonly known_tokens_out?: number
  readonly known_cost_usd?: number | null
  readonly cost_usd?: number | null
  readonly exact_cost_usd?: string | null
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
  readonly kind?: SkillEvaluationKind
  readonly reasons_expire_at?: string | null
  readonly case_indexes?: readonly number[] | null
  readonly repeats?: number | null
  readonly baseline_comparison?: boolean | null
  readonly max_trials?: number | null
  readonly completed_trials?: number | null
  readonly unmeasured_trials?: number | null
  readonly reason_code?: string | null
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

export type SkillCaseValue =
  | JsonPrimitive
  | LosslessNumber
  | SkillCaseObject
  | readonly SkillCaseValue[]
export type SkillCaseObject = { readonly [key: string]: SkillCaseValue }

export type SkillEvaluationSet = {
  readonly id: string
  readonly skill_id: string
  readonly name: string
  readonly description?: string | null
  readonly source_kind: string
  readonly evals: readonly SkillCaseValue[]
  readonly expectations_schema_version: number
  readonly latest_run?: SkillEvaluationRun | null
  readonly latest_agent_run?: SkillEvaluationRun | null
  readonly latest_visible_id?: string | null
  readonly created_at: string
  readonly updated_at: string
}

export type SkillEvaluationSetCreate = {
  readonly name: string
  readonly description?: string | null
  readonly evals: readonly SkillCaseValue[]
}

export type SkillEvaluationSetUpdate = {
  readonly name?: string | null
  readonly description?: string | null
  readonly evals?: readonly SkillCaseValue[] | null
}

export type SkillEvaluationRunCancelRequest = {
  readonly reason?: string
}

export type SkillEvaluationTrial = {
  readonly id: string
  readonly run_id: string
  readonly case_index: number
  readonly repeat_index: number
  readonly arm: SkillEvaluationArm
  readonly status: 'running' | 'completed' | 'failed' | 'unmeasured'
  readonly reason_code: string | null
  readonly passed: boolean | null
  readonly scores?: Partial<
    Record<
      | 'skill_execution'
      | 'skill_efficiency'
      | 'security'
      | 'activation'
      | 'script_execution'
      | 'workflow_order'
      | 'error_recovery',
      number | null
    >
  > | null
  readonly checks?:
    | readonly {
        readonly check_index: number
        readonly passed: boolean | null
        readonly applicable: boolean
      }[]
    | null
  readonly goal_met?: number | null
  readonly tokens_in: number | null
  readonly tokens_out: number | null
  readonly cost_usd: string | null
  readonly model_calls: number | null
  readonly command_count: number | null
  readonly duration_ms: number | null
  readonly record_status: 'available' | 'unavailable' | 'expired'
  readonly created_at: string
  readonly completed_at?: string | null
}

export type SkillEvaluationTrialDetail = SkillEvaluationTrial & {
  readonly grade: {
    readonly reason?: string | null
    readonly criteria?: Readonly<Record<string, boolean>> | null
    readonly goal_met?: number | null
  } | null
  readonly files:
    | readonly {
        readonly name: string
        readonly size_bytes: number
        readonly sha256: string
      }[]
    | null
  readonly record: {
    readonly steps: readonly {
      readonly step_id: number
      readonly source: string
      readonly message?: JsonValue
      readonly tool_calls?: readonly {
        readonly tool_call_id: string
        readonly function_name: string
        readonly arguments?: JsonValue
      }[]
      readonly observation?: {
        readonly results?: readonly {
          readonly source_call_id: string
          readonly content?: JsonValue
        }[]
      }
    }[]
  } | null
}
