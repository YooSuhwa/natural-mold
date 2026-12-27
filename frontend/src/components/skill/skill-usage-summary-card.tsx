'use client'

import { useTranslations } from 'next-intl'

import { Skeleton } from '@/components/ui/skeleton'
import { useSkillUsage } from '@/lib/hooks/use-skill-usage'
import { formatDisplayNumber, formatDisplayUsd } from '@/lib/utils/display-format'

export function SkillUsageSummaryCard({ skillId }: { readonly skillId: string }) {
  const t = useTranslations('skill.detailDialog.evaluation.usage')
  const { data: usage, isLoading } = useSkillUsage(skillId)

  if (isLoading) {
    return <Skeleton className="h-24 w-full rounded-lg" />
  }
  if (!usage) return null

  const stats = [
    {
      key: 'tokens',
      label: t('tokens'),
      value: formatDisplayNumber(usage.tokens_in + usage.tokens_out),
    },
    {
      key: 'cost',
      label: t('cost'),
      value:
        usage.priced_event_count > 0
          ? formatDisplayUsd(usage.cost_usd)
          : usage.unpriced_token_event_count > 0
            ? t('costUnknown')
            : t('noCost'),
    },
    {
      key: 'evaluationRuns',
      label: t('evaluationRuns'),
      value: formatDisplayNumber(usage.evaluation_run_count),
    },
    {
      key: 'executions',
      label: t('executions'),
      value: formatDisplayNumber(usage.chat_execution_count),
    },
  ]

  return (
    <section
      className="min-w-0 rounded-lg border border-border/70 p-3 break-keep wrap-anywhere"
      data-testid="skill-usage-summary-card"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-sm font-semibold">{t('title')}</h3>
        <span className="text-xs text-muted-foreground">{t('window', { days: usage.days })}</span>
      </div>
      <p className="mt-1 text-xs text-muted-foreground">{t('scope')}</p>
      <dl className="mt-3 grid grid-cols-2 gap-2 sm:grid-cols-4">
        {stats.map((stat) => (
          <div key={stat.key} className="rounded-lg bg-muted/40 p-2">
            <dt className="text-xs text-muted-foreground">{stat.label}</dt>
            <dd className="mt-1 text-sm font-semibold tabular-nums">{stat.value}</dd>
          </div>
        ))}
      </dl>
      {usage.unpriced_token_event_count > 0 ? (
        <p className="mt-2 text-xs text-muted-foreground">
          {t('unpricedHint', { count: usage.unpriced_token_event_count })}
        </p>
      ) : null}
    </section>
  )
}
