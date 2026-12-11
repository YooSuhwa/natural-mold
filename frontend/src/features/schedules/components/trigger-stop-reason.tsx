'use client'

import { useTranslations } from 'next-intl'
import { CircleSlashIcon } from 'lucide-react'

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
    <p className="flex items-center gap-1 text-xs text-status-danger">
      <CircleSlashIcon className="size-3" aria-hidden="true" />
      {t('label', { reason: t(`reasons.${reason}`) })}
    </p>
  )
}
