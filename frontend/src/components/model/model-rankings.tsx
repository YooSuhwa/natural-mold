'use client'

import { Info } from 'lucide-react'
import { useTranslations } from 'next-intl'

import { cn } from '@/lib/utils'
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'
import type { ModelRankingKey, ModelRankings } from '@/lib/types/model'

export const RANKING_META: Record<
  ModelRankingKey,
  { labelKey: string; shortKey: string; tooltipKey: string; format: 'integer' | 'decimal' }
> = {
  lmarena: {
    labelKey: 'items.lmarena.label',
    shortKey: 'items.lmarena.short',
    tooltipKey: 'items.lmarena.tooltip',
    format: 'integer',
  },
  livebench: {
    labelKey: 'items.livebench.label',
    shortKey: 'items.livebench.short',
    tooltipKey: 'items.livebench.tooltip',
    format: 'decimal',
  },
  aa_index: {
    labelKey: 'items.aa_index.label',
    shortKey: 'items.aa_index.short',
    tooltipKey: 'items.aa_index.tooltip',
    format: 'decimal',
  },
}

export function formatRankingValue(
  value: number | null | undefined,
  format: 'integer' | 'decimal',
): string | null {
  if (value === null || value === undefined) return null
  if (typeof value !== 'number' || !Number.isFinite(value)) return null
  return format === 'integer' ? Math.round(value).toString() : value.toFixed(1)
}

interface RankingCellProps {
  value: number | null | undefined
  format: 'integer' | 'decimal'
  className?: string
}

export function RankingCell({ value, format, className }: RankingCellProps) {
  const t = useTranslations('model.rankings')
  const formatted = formatRankingValue(value, format)
  if (formatted === null) {
    return (
      <span className={cn('text-xs text-muted-foreground', className)} aria-label={t('noData')}>
        —
      </span>
    )
  }
  return <span className={cn('font-mono text-xs tabular-nums', className)}>{formatted}</span>
}

interface RankingHeaderProps {
  rankingKey: ModelRankingKey
}

export function RankingHeader({ rankingKey }: RankingHeaderProps) {
  const t = useTranslations('model.rankings')
  const meta = RANKING_META[rankingKey]
  return (
    <span className="inline-flex items-center gap-1">
      {t(meta.shortKey)}
      <Tooltip>
        <TooltipTrigger
          render={(triggerProps) => (
            <span
              {...triggerProps}
              role="img"
              aria-label={t('info', { label: t(meta.labelKey) })}
              className="inline-flex cursor-help items-center text-muted-foreground"
              onClick={(e) => e.stopPropagation()}
            >
              <Info className="size-3" />
            </span>
          )}
        />
        <TooltipContent>{t(meta.tooltipKey)}</TooltipContent>
      </Tooltip>
    </span>
  )
}

interface RankingsSectionProps {
  rankings: ModelRankings | null | undefined
  className?: string
  emptyHint?: string
}

export function RankingsSection({ rankings, className, emptyHint }: RankingsSectionProps) {
  const t = useTranslations('model.rankings')
  const items = (Object.keys(RANKING_META) as ModelRankingKey[]).map((key) => ({
    key,
    meta: RANKING_META[key],
    value: rankings?.[key],
  }))
  const hasAny = items.some((i) => formatRankingValue(i.value, i.meta.format) !== null)

  return (
    <section
      data-testid="model-rankings"
      className={cn('rounded-lg border bg-muted/30 p-3', className)}
    >
      <div className="mb-2 flex items-center justify-between">
        <h3 className="text-xs font-semibold">{t('title')}</h3>
        <Tooltip>
          <TooltipTrigger
            render={(triggerProps) => (
              <span
                {...triggerProps}
                role="img"
                aria-label={t('summaryInfo')}
                className="inline-flex cursor-help items-center text-muted-foreground"
              >
                <Info className="size-3" />
              </span>
            )}
          />
          <TooltipContent>{t('tooltip')}</TooltipContent>
        </Tooltip>
      </div>

      <div className="grid grid-cols-3 gap-2">
        {items.map(({ key, meta, value }) => {
          const formatted = formatRankingValue(value, meta.format)
          return (
            <div
              key={key}
              data-ranking={key}
              className="flex flex-col gap-0.5 rounded-md border bg-background px-3 py-2"
            >
              <span className="moldy-ui-micro font-medium uppercase tracking-wide text-muted-foreground">
                {t(meta.labelKey)}
              </span>
              {formatted ? (
                <span className="font-mono text-sm tabular-nums">{formatted}</span>
              ) : (
                <span className="text-sm text-muted-foreground">—</span>
              )}
            </div>
          )
        })}
      </div>

      {!hasAny && (
        <p className="mt-2 moldy-ui-caption text-muted-foreground">{emptyHint ?? t('emptyHint')}</p>
      )}
    </section>
  )
}

interface RankingBadgeProps {
  rankingKey: ModelRankingKey
  value: number | null | undefined
  className?: string
}

export function RankingBadge({ rankingKey, value, className }: RankingBadgeProps) {
  const t = useTranslations('model.rankings')
  const meta = RANKING_META[rankingKey]
  const formatted = formatRankingValue(value, meta.format)
  if (formatted === null) return null
  const label = t(meta.labelKey)
  return (
    <span
      data-ranking-badge={rankingKey}
      className={cn(
        'inline-flex items-center gap-1 rounded-full bg-muted px-1.5 py-0.5 font-mono moldy-ui-micro tabular-nums text-foreground/80 ring-1 ring-inset ring-border',
        className,
      )}
      title={t('badgeTitle', { label, value: formatted })}
    >
      <span className="font-sans uppercase tracking-wide text-muted-foreground">
        {t(meta.shortKey)}
      </span>
      {formatted}
    </span>
  )
}

export function rankingScoreFor(rankings: ModelRankings | null | undefined): number {
  if (!rankings) return -1
  if (typeof rankings.lmarena === 'number') return rankings.lmarena
  if (typeof rankings.livebench === 'number') return rankings.livebench + 100_000
  if (typeof rankings.aa_index === 'number') return rankings.aa_index
  return -1
}
