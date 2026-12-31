import { conversationGateFailure, type ConversationGateNotice } from './conversation-gate-error'

const recoveryErrorCodes = [
  'skill_plan_changed',
  'skill_plan_missing',
  'skill_access_revoked',
  'skill_budget_exceeded',
  'skill_quote_expired',
  'skill_provider_unknown',
  'skill_save_pending',
  'skill_engine_unavailable',
  'skill_input_missing',
  'skill_review_changed',
  'skill_version_conflict',
  'skill_lookup_failed',
  'skill_connection_required',
  'skill_provider_unavailable',
  'skill_inspection_missing',
  'skill_inspection_held',

  'recovery_effect_unconfirmed',
  'recovery_steer_unconfirmed',
  'recovery_checkpoint_unavailable',
  'recovery_policy_changed',
  'recovery_limit_reached',
  'recovery_model_attempt_limit',
  'recovery_model_attempt_unproven',
  'recovery_output_started',
  'recovery_authority_revoked',
  'recovery_launch_failed',
  'recovery_disabled',
  'recovery_tool_not_allowed',
  'tool_result_unavailable',
  'tool_receipt_conflict',
  'tool_call_in_progress',
  'moldy_input_limit_missing',
  'moldy_input_limit_exceeded',
  'model_refused',
  'team_wait_skipped',
  'output_truncated',
  'call_limit_reached',
  'repeated_steps',
  'provider_disconnected',
  'provider_failed',
  'provider_temporarily_unavailable',
  'provider_rate_limited',
  'provider_access_denied',
  'provider_invalid_request',
  'provider_insufficient_balance',
  'provider_model_retired',
  'provider_context_exceeded',
  'external_service_timeout',
  'external_service_disconnected',
  'external_service_failed',
  'external_address_blocked',
  'external_address_unknown',
] as const

export type RecoveryErrorCode = (typeof recoveryErrorCodes)[number] | ConversationGateNotice

export function recoveryErrorCode(value: unknown): RecoveryErrorCode | undefined {
  return conversationGateFailure(value)?.notice ?? recoveryErrorCodes.find((code) => code === value)
}

export function blocksInputRetry(code: RecoveryErrorCode | undefined): boolean {
  return (
    code === 'provider_access_denied' ||
    code === 'provider_invalid_request' ||
    code === 'provider_insufficient_balance' ||
    code === 'provider_model_retired' ||
    code === 'provider_context_exceeded' ||
    code === 'skill_provider_unknown' ||
    code === 'skill_save_pending' ||
    code === 'gate_blocked' ||
    code === 'gate_private_edit' ||
    code === 'gate_unsupported' ||
    code === 'gate_limit' ||
    code === 'recovery_effect_unconfirmed' ||
    code === 'recovery_steer_unconfirmed' ||
    code === 'recovery_output_started' ||
    code === 'recovery_model_attempt_limit' ||
    code === 'recovery_model_attempt_unproven'
  )
}
