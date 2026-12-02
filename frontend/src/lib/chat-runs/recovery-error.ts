import { conversationGateFailure, type ConversationGateNotice } from './conversation-gate-error'

const recoveryErrorCodes = [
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
  // Not a recovery stop, but a failure with its own notice: the provider declined (A2).
  'model_refused',
] as const

export type RecoveryErrorCode = (typeof recoveryErrorCodes)[number] | ConversationGateNotice

export function recoveryErrorCode(value: unknown): RecoveryErrorCode | undefined {
  return conversationGateFailure(value)?.notice ?? recoveryErrorCodes.find((code) => code === value)
}

/** Block an identical retry when policy rejected it or recovery requires review. */
export function blocksInputRetry(code: RecoveryErrorCode | undefined): boolean {
  return (
    code === 'gate_blocked' ||
    code === 'gate_unsupported' ||
    code === 'gate_limit' ||
    code === 'recovery_effect_unconfirmed' ||
    code === 'recovery_steer_unconfirmed' ||
    code === 'recovery_output_started' ||
    code === 'recovery_model_attempt_limit' ||
    code === 'recovery_model_attempt_unproven'
  )
}
