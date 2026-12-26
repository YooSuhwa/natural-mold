'use client'

import { useFormatter, useTranslations } from 'next-intl'
import { toast } from 'sonner'

import { Button } from '@/components/ui/button'
import { useOrgErrorMessage } from '@/features/organizations/lib/error-message'
import { useResetModelHealth } from '@/lib/hooks/use-health'
import type { ModelLiveState } from '@/lib/types/health'

interface ResetProps {
  modelId: string
  version: string
  tenantId?: string
}

export function ResetModelHealth({ modelId, version, tenantId }: ResetProps) {
  const t = useTranslations('orgAdmin.companySettings.models.routes')
  const errorMessage = useOrgErrorMessage()
  const reset = useResetModelHealth(tenantId)
  return (
    <Button
      size="sm"
      variant="outline"
      disabled={reset.isPending}
      onClick={() =>
        reset.mutate(
          { modelId, version },
          {
            onSuccess: () => toast.success(t('resetDone')),
            onError: (err) => toast.error(errorMessage(err)),
          },
        )
      }
    >
      {t('reset')}
    </Button>
  )
}

export function ModelRouteState({ state }: { state: Partial<ModelLiveState> }) {
  const t = useTranslations('orgAdmin.companySettings.models.routes')
  const format = useFormatter()
  if (!state.live_state || state.live_state === 'closed') return null
  return (
    <span className="flex flex-col gap-0.5 text-xs text-muted-foreground">
      <span className="font-medium text-foreground">
        {state.live_state === 'half_open' ? t('checking') : t('paused')}
      </span>
      {state.live_state === 'open' && state.open_until ? (
        <span>
          {t('retryAt', {
            time: format.dateTime(new Date(state.open_until), {
              hour: 'numeric',
              minute: '2-digit',
              second: '2-digit',
            }),
          })}
        </span>
      ) : null}
    </span>
  )
}
