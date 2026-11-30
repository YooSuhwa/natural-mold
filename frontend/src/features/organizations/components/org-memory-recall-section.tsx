'use client'

import { useTranslations } from 'next-intl'
import { toast } from 'sonner'
import { ApiErrorState } from '@/components/shared/api-error-state'
import { SettingsSectionCard } from '@/components/shared/settings-section-card'
import { Skeleton } from '@/components/ui/skeleton'
import { useMemoryVectorStatus, useUpdateMemoryVector } from '@/lib/hooks/use-memory'
import type { MemoryVectorRecallMode } from '@/lib/types/memory'
import { OrgSelectField } from './org-select-field'

const MODES = ['off', 'shadow', 'serve'] as const

export function OrgMemoryRecallSection({ orgId, canEdit }: { orgId: string; canEdit: boolean }) {
  const t = useTranslations('appSettings.memory.vector')
  const status = useMemoryVectorStatus()
  const update = useUpdateMemoryVector()
  const data = status.data

  function save(mode: MemoryVectorRecallMode) {
    if (!canEdit || !data?.model || data.quality_floor == null || mode === data.recall_mode) return
    update.mutate(
      { model_id: data.model.id, expected_org_id: orgId, confirm_count: 0, recall_mode: mode },
      {
        onSuccess: () => toast.success(t('recallSaved')),
        onError: (error) => {
          toast.error(error instanceof Error ? error.message : t('failed'))
          void status.refetch()
        },
      },
    )
  }

  return (
    <SettingsSectionCard title={t('title')}>
      {status.isLoading ? (
        <Skeleton className="h-16 w-full" />
      ) : !data ? (
        <ApiErrorState error={status.error} onRetry={() => void status.refetch()} />
      ) : (
        <OrgSelectField
          id="memory-vector-recall-mode"
          label={t('recallLabel')}
          description={
            !data.model
              ? t('currentOff')
              : data.quality_floor == null
                ? t('floorUnmeasured')
                : t(`recallHelp.${data.recall_mode}`)
          }
          value={data.recall_mode}
          options={MODES}
          optionLabel={(mode) => t(`recallModes.${mode}`)}
          disabled={!canEdit || !data.model || data.quality_floor == null || update.isPending}
          onChange={save}
        />
      )}
    </SettingsSectionCard>
  )
}
