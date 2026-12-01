import { recoveryErrorCode, type RecoveryErrorCode } from '@/lib/chat-runs/recovery-error'
import { parsePartialModelOutput, type PartialModelOutput } from './partial-model-output'

export type TerminalNoticeStatus = 'canceled' | 'canceling' | 'stale' | 'failed'

export const TERMINAL_NOTICE_STATUSES: readonly TerminalNoticeStatus[] = [
  'canceled',
  'canceling',
  'stale',
  'failed',
]

export interface ThreadRunNotice {
  readonly id: string
  readonly status: TerminalNoticeStatus
  readonly errorMessage?: string
  readonly recoveryError?: RecoveryErrorCode
  readonly partialOutput?: PartialModelOutput | null
}

export function isTerminalNoticeStatus(value: unknown): value is TerminalNoticeStatus {
  return (
    typeof value === 'string' && TERMINAL_NOTICE_STATUSES.includes(value as TerminalNoticeStatus)
  )
}

export function terminalRunNotice(
  run: {
    id?: unknown
    status?: unknown
    error_code?: unknown
    error_message?: unknown
  },
  checkpointPartialOutput?: unknown,
): ThreadRunNotice | null {
  const { id, status } = run
  if (typeof id !== 'string' || !isTerminalNoticeStatus(status)) return null
  const recoveryError = status === 'failed' ? recoveryErrorCode(run.error_code) : undefined
  if (recoveryError) return { id, status, recoveryError }
  if (status === 'failed' && run.error_code === 'partial_model_stream') {
    return { id, status, partialOutput: parsePartialModelOutput(checkpointPartialOutput) }
  }
  const rawErrorMessage = run.error_message
  const errorMessage =
    status === 'failed' && typeof rawErrorMessage === 'string' && rawErrorMessage.trim()
      ? rawErrorMessage
      : undefined
  return errorMessage ? { id, status, errorMessage } : { id, status }
}
