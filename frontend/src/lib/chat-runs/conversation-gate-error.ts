const notices = {
  CONVERSATION_GATE_POLICY_BLOCKED: 'gate_blocked',
  CONVERSATION_GATE_PRIVATE_EDIT: 'gate_private_edit',
  CONVERSATION_GATE_UNSUPPORTED_FIELD: 'gate_unsupported',
  CONVERSATION_GATE_LIMIT_EXCEEDED: 'gate_limit',
  CONVERSATION_GATE_INVALID_ADMISSION: 'gate_blocked',
  CONVERSATION_GATE_DETECTOR_UNAVAILABLE: 'gate_unavailable',
  CONVERSATION_GATE_DIGEST_KEY_UNAVAILABLE: 'gate_unavailable',
  CONVERSATION_GATE_TIMEOUT: 'gate_unavailable',
  CONVERSATION_GATE_STALE_POLICY: 'gate_unavailable',
  CONVERSATION_GATE_ROLLOUT_PAUSED: 'gate_unavailable',
  CONVERSATION_GATE_WORKER_INCOMPATIBLE: 'gate_unavailable',
} as const

export const KEYS_UNAVAILABLE = 'CONVERSATION_KEYS_UNAVAILABLE'

export type ConversationGateNotice = (typeof notices)[keyof typeof notices]

export function conversationGateFailure(code: unknown) {
  if (typeof code !== 'string' || !code.startsWith('CONVERSATION_GATE_')) return undefined
  if (!Object.hasOwn(notices, code)) {
    return { code: 'CONVERSATION_GATE_UNKNOWN', notice: 'gate_blocked' as const }
  }
  return { code, notice: notices[code as keyof typeof notices] }
}

export function conversationGateFailureFromError(error: unknown) {
  return error instanceof Error && 'code' in error ? conversationGateFailure(error.code) : undefined
}
