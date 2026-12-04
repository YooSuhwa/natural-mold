'use client'

import { useTranslations } from 'next-intl'

import { ApiErrorState } from '@/components/shared/api-error-state'
import { SettingsSectionCard } from '@/components/shared/settings-section-card'
import { Skeleton } from '@/components/ui/skeleton'
import { useOrgLimits, useSaveMemberDefaultLimit } from '@/lib/hooks/use-org-governance'
import { formatDisplayDate } from '@/lib/utils/display-format'
import { MemberBudgetForm } from './member-budget-form'
import { usd } from '../lib/amount'

/**
 * S08 "사용 한도" (H-06, `GET|PUT /api/orgs/{id}/limits`): this month's use against the
 * company-set organization limit (read-only) and the member default monthly limit.
 */
export function OrgLimitsSection({ orgId, canEdit }: { orgId: string; canEdit: boolean }) {
  const t = useTranslations('orgAdmin.settings.limits')
  const limits = useOrgLimits(orgId)
  const save = useSaveMemberDefaultLimit(orgId)
  return (
    <SettingsSectionCard title={t('title')} description={t('description')}>
      {limits.isPending ? (
        <Skeleton className="h-24 w-full" />
      ) : limits.data ? (
        <div className="space-y-4">
          <p className="text-sm">
            {t('usage', {
              used: usd(limits.data.used, true) ?? '',
              limit: usd(limits.data.monthly_spend_limit, true) ?? t('noLimit'),
            })}
          </p>
          <p className="text-xs text-muted-foreground">
            {t('resets', { date: formatDisplayDate(limits.data.resets_at) })}
          </p>
          <MemberBudgetForm
            key={orgId}
            view={limits.data}
            defaults
            editable={canEdit}
            pending={save.isPending}
            refresh={limits.refetch}
            save={(changes, version) => save.mutateAsync({ limit: changes, version })}
          />
        </div>
      ) : (
        <ApiErrorState error={limits.error} onRetry={() => void limits.refetch()} />
      )}
    </SettingsSectionCard>
  )
}
