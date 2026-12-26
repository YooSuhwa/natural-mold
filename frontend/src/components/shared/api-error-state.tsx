'use client'

import { useState, type ReactNode } from 'react'
import Link from 'next/link'
import { useTranslations } from 'next-intl'
import { AlertCircleIcon, LockKeyholeIcon, SearchXIcon } from 'lucide-react'

import { EmptyState } from './empty-state'
import { PermissionRequiredState } from '@/components/access-requests/permission-required-state'
import { ReadinessDialog } from '@/components/readiness/readiness-dialog'
import { Button, buttonVariants } from '@/components/ui/button'
import { ApiError, mapApiErrorToUiState, type ApiErrorUiKind } from '@/lib/api/client'
import type { RequestLevel, RequestableType } from '@/lib/types/access-request'
import { cn } from '@/lib/utils'

export const API_ERROR_MESSAGE_KEY: Record<ApiErrorUiKind, string> = {
  unauthenticated: 'unauthenticated',
  permission_required: 'permissionRequired',
  capability_required: 'capabilityRequired',
  org_access_denied: 'orgAccessDenied',
  tenant_suspended: 'tenantSuspended',
  not_found: 'notFound',
  agent_not_ready: 'agentNotReady',
  quota_exceeded: 'quotaExceeded',
  authz_unavailable: 'authzUnavailable',
  unknown: 'unknown',
}

const API_ERROR_CODE_MESSAGE_KEY: Record<string, string | undefined> = {
  registration_not_approved: 'registrationNotApproved',
  registration_review_required: 'registrationReviewRequired',
  skill_owner_required: 'skillOwnerRequired',
}

export interface ApiErrorResource {
  type: RequestableType
  id: string
  name?: string | null
  levels?: readonly RequestLevel[]
}

interface ApiErrorStateProps {
  error: unknown
  resource?: ApiErrorResource
  onRetry?: () => void
  children?: ReactNode
}

export function ApiErrorState({ error, resource, onRetry, children }: ApiErrorStateProps) {
  const t = useTranslations('common.apiError')
  const ui = mapApiErrorToUiState(error)
  const [readinessOpen, setReadinessOpen] = useState(false)

  if (ui.kind === 'permission_required' && ui.error && resource) {
    return (
      <PermissionRequiredState
        error={ui.error}
        resourceType={resource.type}
        resourceId={resource.id}
        resourceName={resource.name}
        levels={resource.levels}
      >
        {children}
      </PermissionRequiredState>
    )
  }

  const neutral = [
    'not_found',
    'capability_required',
    'permission_required',
    'org_access_denied',
  ].includes(ui.kind)
  const key = API_ERROR_MESSAGE_KEY[ui.kind]
  const Icon =
    ui.kind === 'not_found'
      ? SearchXIcon
      : ui.kind.endsWith('_required') || ui.kind === 'org_access_denied'
        ? LockKeyholeIcon
        : AlertCircleIcon
  if (neutral)
    return (
      <div role="alert" data-error-kind={ui.kind}>
        <EmptyState
          kind={ui.kind === 'not_found' ? undefined : 'forbidden'}
          icon={<Icon aria-hidden />}
          title={t(`${key}.title`)}
          description={t(`${key}.description`)}
          action={
            children ?? (
              <Link href="/" className={buttonVariants({ variant: 'outline', size: 'sm' })}>
                {t('home')}
              </Link>
            )
          }
        />
      </div>
    )
  const requestId =
    error instanceof ApiError && (ui.kind === 'unknown' || error.status >= 500)
      ? error.requestId
      : null
  const readinessAgent = ui.kind === 'agent_not_ready' ? ui.agentId : null

  return (
    <div role="alert" data-error-kind={ui.kind} className="moldy-error-state">
      <Icon className="size-8 text-muted-foreground" aria-hidden="true" />
      <div>
        <p className="text-sm font-semibold text-foreground">{t(`${key}.title`)}</p>
        <p className="mt-1 text-sm text-muted-foreground">{t(`${key}.description`)}</p>
        {requestId ? (
          <p className="mt-1 break-all text-xs text-muted-foreground">
            {t('requestId', { id: requestId })}
          </p>
        ) : null}
      </div>
      <div className="flex flex-wrap justify-center gap-2">
        {ui.kind === 'unauthenticated' ? (
          <Link href="/login" className={cn(buttonVariants({ size: 'sm' }))}>
            {t('login')}
          </Link>
        ) : null}
        {readinessAgent ? (
          <Button size="sm" onClick={() => setReadinessOpen(true)}>
            {t('agentNotReady.check')}
          </Button>
        ) : null}
        {ui.retryable && onRetry ? (
          <Button variant="outline" size="sm" onClick={onRetry}>
            {t('retry')}
          </Button>
        ) : null}
        {children}
      </div>
      {readinessAgent ? (
        <ReadinessDialog
          open={readinessOpen}
          onOpenChange={setReadinessOpen}
          agentId={readinessAgent}
        />
      ) : null}
    </div>
  )
}

export function useApiErrorMessage(): (error: unknown, fallback: string) => string {
  const t = useTranslations('common.apiError')
  return (error, fallback) => {
    const code = error instanceof ApiError ? API_ERROR_CODE_MESSAGE_KEY[error.code] : undefined
    if (code) return t(`codes.${code}`)
    const { kind } = mapApiErrorToUiState(error)
    return kind === 'unknown' ? fallback : t(`${API_ERROR_MESSAGE_KEY[kind]}.description`)
  }
}
