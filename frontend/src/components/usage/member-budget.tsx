'use client'

import { useLocale, useTranslations } from 'next-intl'
import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import type { useMyUsageBudget } from '@/lib/hooks/use-my-usage'
import { formatDisplayDateTime, formatDisplayUsd } from '@/lib/utils/display-format'
import type { BudgetRecovery } from '@/lib/types/usage'

export function budgetAmount(value: string, locale: string, lessThanCent: string): string {
  const n = Number(value)
  if (n > 0 && n < 0.01) return lessThanCent
  return formatDisplayUsd(n, { locale, currencyDisplay: 'narrowSymbol', maximumFractionDigits: 2 })
}

export function budgetDate(value: string, locale: string) {
  return formatDisplayDateTime(value, {
    locale,
    timeZone: Intl.DateTimeFormat().resolvedOptions().timeZone,
    format: {
      year: 'numeric',
      month: 'short',
      day: 'numeric',
      weekday: 'short',
      hour: 'numeric',
      minute: '2-digit',
      timeZoneName: 'short',
    },
  })
}

export function BudgetNotice({ budget }: { budget: BudgetRecovery }) {
  const t = useTranslations('usage.memberBudget')
  const locale = useLocale()
  const reasons = budget.blocking_reasons.map((r) => t(`reason.${r}`)).join(t('separator'))
  return (
    <p role="status" className="moldy-status-warn px-3 py-2 text-sm">
      {t('exhausted', { reasons })}
      {' · '}
      {budget.recovery === 'reset' && budget.retry_at
        ? t('retryAt', { when: budgetDate(budget.retry_at, locale) })
        : t('policyChange')}
    </p>
  )
}

export function MemberBudget({
  query,
  detail = true,
}: {
  query: ReturnType<typeof useMyUsageBudget>
  detail?: boolean
}) {
  const t = useTranslations('usage.memberBudget')
  const locale = useLocale()
  if (query.isError)
    return (
      <div role="alert" className="space-y-2">
        <p>{t('error')}</p>
        <Button variant="outline" size="sm" onClick={() => void query.retry()}>
          {t('retry')}
        </Button>
      </div>
    )
  if (!query.data) return <Skeleton aria-label={t('loading')} className="h-16 w-full" />
  const budget = query.data
  return (
    <section aria-label={t('available')} className="space-y-3">
      <div>
        <p className="text-sm text-muted-foreground">{t('available')}</p>
        <p className="font-heading text-xl font-semibold tabular-nums">
          {budget.available_amount === null
            ? t('unset')
            : budgetAmount(budget.available_amount, locale, t('lessThanCent'))}
        </p>
        {budget.available_reason && (
          <p className="text-xs text-muted-foreground">
            {t('binding', { reason: t(`reason.${budget.available_reason}`) })}
          </p>
        )}
      </div>
      {budget.is_blocked && <BudgetNotice budget={budget} />}
      {budget.periods.map((p) => (
        <div key={p.period} className="space-y-1 border-t pt-2">
          <div className="flex justify-between gap-3 text-sm">
            <strong>{t(`period.${p.period}`)}</strong>
            <span className="tabular-nums">
              {t('remaining', { amount: budgetAmount(p.remaining, locale, t('lessThanCent')) })}
            </span>
          </div>
          {detail && (
            <>
              <p className="text-xs text-muted-foreground">
                {t('usedOf', {
                  used: budgetAmount(p.used, locale, t('lessThanCent')),
                  limit: budgetAmount(p.limit, locale, t('lessThanCent')),
                })}{' '}
                · {t(`source.${p.source}`)}
              </p>
              <p className="text-xs text-muted-foreground">
                {t('resets', { when: budgetDate(p.resets_at, locale) })}
              </p>
            </>
          )}
        </div>
      ))}
    </section>
  )
}
