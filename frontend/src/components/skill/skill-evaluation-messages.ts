import { useTranslations } from 'next-intl'
import { ApiError } from '@/lib/api/client'
import type { SkillEvaluationRun, SkillEvaluationTrial } from '@/lib/types/skill-evaluation'

const messages = new Set([
  'skill_held',
  'timeout',
  'evaluation_interrupted',
  'provider_unknown',
  'provider_blocked',
  'provider_over_limit',
  'invalid_case_indexes',
  'invalid_agent_options',
  'invalid_material',
  'invalid_cases',
  'invalid_trigger_run',
  'consent_required',
  'quote_changed',
  'quote_expired',
  'evaluation_disabled',
  'agent_disabled',
  'permission_required',
  'no_script',
  'unsupported_skill',
  'sandbox_unavailable',
  'grader_unavailable',
  'network_required',
  'credential_required',
  'agent_tools_unsupported',
  'model_unavailable',
  'pricing_unavailable',
  'approval_required',
  'step_limit',
  'trial_timeout',
  'context_limit',
  'tool_limit',
  'invalid_tool_call',
  'sandbox_error',
  'grader_error',
  'evidence_missing',
  'no_criteria',
  'evaluation_changed',
  'cancelled',
  'unsafe',
  'cleanup_pending',
  'denied',
  'expired',
  'provider_stopped',
  'unreserved',
])

const aliases = new Map([
  ['interrupted: process restarted', 'restarted'],
  ['run_timeout', 'timeout'],
  ['SKILL_EVALUATION_TIMEOUT', 'timeout'],
  ['SKILL_EVALUATION_QUEUE_FULL', 'queue_full'],
  ['SKILL_EVALUATION_RUN_NOT_CANCELLABLE', 'not_cancellable'],
  ['SKILL_FEEDBACK_INVALID', 'invalid_feedback'],
  ['unknown_price', 'pricing_unavailable'],
  ['unknown_limit', 'pricing_unavailable'],
  ['budget_exceeded', 'budget'],
  ['insufficient_budget', 'budget'],
  ['budget_limit_exceeded', 'budget'],
  ['skill_agent_evaluation_disabled', 'agent_disabled'],
  ['agent_evaluation_disabled', 'agent_disabled'],
  ['skill_evaluation_disabled', 'evaluation_disabled'],
  ['run_too_long', 'budget'],
  ['empty_run', 'invalid_cases'],
])

export function isEvaluationAccessError(error: unknown): boolean {
  return error instanceof ApiError && [401, 403, 404].includes(error.status)
}

export function useEvaluationMessage() {
  const t = useTranslations('skill.detailDialog.evaluation.agent.failures')
  return (
    value: unknown,
    fallback: 'unknown' | 'quote_error' | 'feedback_error' | 'unavailable' = 'unknown',
  ) => {
    const code = value instanceof ApiError ? value.code : value
    if (typeof code !== 'string') return t(fallback)
    if (/^timeout: evaluation run exceeded [\d.]+s$/.test(code)) return t('timeout')
    const known = messages.has(code) ? code : aliases.get(code)
    if (known) return t(known)
    return t(value instanceof ApiError && value.status === 403 ? 'permission_required' : fallback)
  }
}

export function evaluationFailure(run: SkillEvaluationRun) {
  const reason = run.reason_code ?? run.summary?.reason_code ?? run.error_message
  return typeof reason === 'string' && reason.length
    ? reason
    : run.status === 'failed'
      ? 'unknown'
      : null
}

export function evaluationCostState(run: SkillEvaluationRun, trial?: SkillEvaluationTrial) {
  const usage = run.usage
  if (trial?.cost_usd != null || usage?.exact_cost_usd != null || usage?.cost_usd != null)
    return 'confirmed'
  if (
    trial?.model_calls === 0 ||
    usage?.model_calls === 0 ||
    usage?.measurement_state === 'not_called'
  )
    return 'not_called'
  if ((!usage && !trial) || usage?.measurement_state === 'complete') return 'unavailable'
  return 'pending'
}

export function useEvaluationFailure() {
  const message = useEvaluationMessage()
  const t = useTranslations('skill.detailDialog.evaluation.agent.failures')
  return (run: SkillEvaluationRun, trial?: SkillEvaluationTrial) => {
    const code = trial ? trial.reason_code : evaluationFailure(run)
    if (code === 'provider_unknown') {
      const cost = evaluationCostState(run, trial)
      if (cost === 'pending') return t('providerCostPending')
      if (cost === 'unavailable') return t('providerCostUnavailable')
    }
    return code ? message(code) : null
  }
}
