'use client'

import { useLocale, useTranslations } from 'next-intl'
import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import type { useMyUsageBudget } from '@/lib/hooks/use-my-usage'
import {
  formatDisplayDateTime,
  formatDisplayNumber,
  formatDisplayUsd,
} from '@/lib/utils/display-format'
import type { BudgetRecovery, MemberBudgetPeriod } from '@/lib/types/usage'

export function budgetAmount(value: string, locale: string, lessThanCent: string): string {
  const n = Number(value)
  if (n > 0 && n < 0.01) return lessThanCent
  return formatDisplayUsd(n, { locale, currencyDisplay: 'narrowSymbol', maximumFractionDigits: 2 })
}

function usdUnits(value: string) {
  const parsed = /^(\d{1,12})(?:\.(\d{1,8}))?(?:[eE]([+-]?\d{1,2}))?$/.exec(value)
  if (!parsed) return null
  const [, whole, fraction = '', exponent = '0'] = parsed
  const padding = 8 + Number(exponent) - fraction.length
  if (padding < 0 || padding > 20) return null
  return BigInt(whole + fraction + '0'.repeat(padding))
}

function RemainingPercent({ period }: { period: MemberBudgetPeriod }) {
  const locale = useLocale()
  const t = useTranslations('usage.memberBudget')
  const cap = usdUnits(period.limit)
  const balance = usdUnits(period.remaining)
  if (!cap || balance === null) return null
  const tenths = (balance * BigInt(1000) + cap / BigInt(2)) / cap
  const value = formatDisplayNumber(Number(tenths) / 1000, {
    locale,
    style: 'percent',
    minimumFractionDigits: 1,
    maximumFractionDigits: 1,
  })
  return <p className="text-sm tabular-nums">{t('remainingPercent', { value })}</p>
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
        : budget.recovery === 'policy_change'
          ? t('policyChange')
          : t('retryUnknown')}
    </p>
  )
}

export function MemberBudget({
  query,
  detail = true,
  showMonth = false,
}: {
  query: ReturnType<typeof useMyUsageBudget>
  detail?: boolean
  showMonth?: boolean
}) {
  const t = useTranslations('usage.memberBudget')
  const locale = useLocale()
  const summary = useTranslations('usage.summary')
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
    <section aria-label={t('available')} className="space-y-3 break-keep wrap-anywhere">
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
      {showMonth && (
        <dl className="space-y-1 text-sm tabular-nums">
          <div className="flex flex-wrap justify-between gap-2">
            <dt>{summary('monthCost')}</dt>
            <dd>{budgetAmount(budget.month_totals.cost_usd, locale, t('lessThanCent'))}</dd>
          </div>
          <div className="flex flex-wrap justify-between gap-2">
            <dt>{summary('monthTokens')}</dt>
            <dd>{formatDisplayNumber(budget.month_totals.total_tokens, { locale })}</dd>
          </div>
        </dl>
      )}
      {budget.periods.map((p) => (
        <div key={p.period} className="space-y-1 border-t pt-2">
          <div className="flex flex-wrap justify-between gap-2 text-sm">
            <strong>{t(`period.${p.period}`)}</strong>
            <span className="tabular-nums">
              {t('remaining', { amount: budgetAmount(p.remaining, locale, t('lessThanCent')) })}
            </span>
          </div>
          {detail && (
            <>
              <RemainingPercent period={p} />
              <p className="text-xs text-muted-foreground">
                {t('usedOf', {
                  used: budgetAmount(p.used, locale, t('lessThanCent')),
                  limit: budgetAmount(p.limit, locale, t('lessThanCent')),
                })}{' '}
                · {t(`source.${p.source}`)}
              </p>
              {p.held != null && (
                <p className="text-xs text-muted-foreground tabular-nums">
                  {t('held', { amount: budgetAmount(p.held, locale, t('lessThanCent')) })}
                </p>
              )}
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
