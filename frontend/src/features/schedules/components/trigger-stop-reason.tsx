'use client'

import { useTranslations } from 'next-intl'
import { AlertCircleIcon, CircleSlashIcon } from 'lucide-react'

export const TRIGGER_STOP_REASONS = [
  'permission_revoked',
  'owner_left',
  'org_archived',
  'tenant_suspended',
  'agent_archived',
  'delegation_broken',
  'required_unavailable',
  'auth_required',
  'authz_unavailable',
  'connection_unavailable',
] as const

const FAILURE_CODES = [
  'quota_exceeded',
  'guardrail_blocked',
  'agent_emergency_stopped',
  'agent_identity_error',
  'agent_model_missing',
  'approval_expired',
  'approval_canceled',
  'run_canceled',
  'trigger_inactive',
  'max_runs_reached',
  'end_at_reached',
  'organization_archived',
  'forbidden',
  'llm_credential_required',
  'provider_timeout',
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
  'provider_budget_exceeded',
  'partial_model_stream',
  'model_refused',
  'output_truncated',
  'call_limit_reached',
  'repeated_steps',
  'team_wait_skipped',
  'moldy_input_limit_missing',
  'moldy_input_limit_exceeded',
  'run_failed',
] as const

export type TriggerStopReasonCode = (typeof TRIGGER_STOP_REASONS)[number]

const KNOWN: ReadonlySet<string> = new Set(TRIGGER_STOP_REASONS)

export function stopReasonOf(
  reasonCode: string | null | undefined,
  lastError?: string | null,
): TriggerStopReasonCode | null {
  const candidate = reasonCode ?? lastError?.split(':', 1)[0]?.trim() ?? null
  return candidate && KNOWN.has(candidate) ? (candidate as TriggerStopReasonCode) : null
}

export function TriggerStopReason({
  reasonCode,
  lastError,
}: {
  reasonCode?: string | null
  lastError?: string | null
}) {
  const t = useTranslations('agent.triggerStopReason')
  const reason = stopReasonOf(reasonCode, lastError)
  if (!reason) return null
  return (
    <p className="flex items-start gap-1 text-xs text-status-danger break-keep">
      <CircleSlashIcon className="mt-0.5 size-3 shrink-0" aria-hidden="true" />
      {t('label', { reason: t(`reasons.${reason}`) })}
    </p>
  )
}

export function TriggerFailure({
  reasonCode,
  error,
}: {
  reasonCode?: string | null
  error?: string | null
}) {
  const t = useTranslations('agent.triggerStopReason.failures')
  if (stopReasonOf(reasonCode, error)) {
    return <TriggerStopReason reasonCode={reasonCode} lastError={error} />
  }
  const codes = [reasonCode, error?.split(':', 1)[0]]
  const known = FAILURE_CODES.find((code) => codes.includes(code))
  if (!known && !error) return null
  return (
    <p className="flex items-start gap-1 text-xs text-status-danger break-keep">
      <AlertCircleIcon className="mt-0.5 size-3 shrink-0" aria-hidden="true" />
      {t(known ?? 'run_failed')}
    </p>
  )
}
