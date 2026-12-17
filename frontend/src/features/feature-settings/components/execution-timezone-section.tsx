'use client'

import { useState } from 'react'
import { useTranslations } from 'next-intl'
import { toast } from 'sonner'
import { ApiErrorState } from '@/components/shared/api-error-state'
import { SettingsSectionCard } from '@/components/shared/settings-section-card'
import { Input } from '@/components/ui/input'
import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import { useExecutionTimezone } from '@/lib/hooks/use-feature-settings'
import type { TimezoneView } from '@/lib/api/feature-settings'

export function ExecutionTimezoneSection({ orgId }: { orgId?: string }) {
  const t = useTranslations('appSettings.executionTimezone')
  const { query, save } = useExecutionTimezone(orgId)
  return (
    <SettingsSectionCard
      title={t(orgId ? 'organization' : 'personal')}
      description={t(orgId ? 'orgHint' : 'hint')}
    >
      {query.isLoading ? (
        <Skeleton className="h-10 w-full" />
      ) : query.data ? (
        <TimezoneEditor
          key={query.data.updated_at ?? query.data.timezone ?? 'auto'}
          view={query.data}
          save={save}
        />
      ) : (
        <ApiErrorState error={query.error} onRetry={() => void query.refetch()} />
      )}
    </SettingsSectionCard>
  )
}

function TimezoneEditor({
  view,
  save,
}: {
  view: TimezoneView
  save: ReturnType<typeof useExecutionTimezone>['save']
}) {
  const t = useTranslations('appSettings.executionTimezone')
  const [name, setName] = useState(view.timezone ?? '')
  const value = name.trim() || null
  const changed = value !== view.timezone
  return (
    <div className="space-y-3">
      <Input
        aria-label={t('name')}
        maxLength={100}
        value={name}
        placeholder={t('placeholder')}
        onChange={(e) => setName(e.target.value)}
      />
      <div className="flex flex-wrap gap-2">
        <Button variant="outline" disabled={save.isPending} onClick={() => setName('')}>
          {t('reset')}
        </Button>
        <Button
          disabled={!changed || save.isPending}
          onClick={() =>
            save.mutate(
              { ...view, timezone: value },
              {
                onSuccess: () => toast.success(t('saved')),
                onError: () => toast.error(t('failed')),
              },
            )
          }
        >
          {t('save')}
        </Button>
      </div>
    </div>
  )
}
