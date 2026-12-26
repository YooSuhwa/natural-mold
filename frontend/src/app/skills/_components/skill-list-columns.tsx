'use client'

import type { ReactNode } from 'react'
import type { ColumnDef } from '@tanstack/react-table'
import type { useTranslations } from 'next-intl'

import { skillListStatus, visibleSkillHealth } from '@/lib/skill-state-filters'
import { StatusChip } from '@/components/shared/status-chip'
import { SkillName } from './skill-row-actions'
import { OriginBadge } from '@/components/marketplace/badges/origin-badge'
import { Badge } from '@/components/ui/badge'
import { SkillEvaluationSummaryBadge } from '@/components/skill/skill-evaluation-summary-badge'
import { SkillHealthBadge } from '@/components/skill/skill-health-badge'
import { formatDisplayDate } from '@/lib/utils/display-format'
import type { Skill } from '@/lib/types/skill'

export function buildSkillColumns({
  t,
  locale,
  actions,
}: {
  t: ReturnType<typeof useTranslations<'skill'>>
  locale: string
  actions: (skill: Skill) => ReactNode
}): ColumnDef<Skill, unknown>[] {
  return [
    {
      accessorKey: 'name',
      header: t('columns.skill'),
      cell: ({ row, table }) => (
        <div className="min-w-0 max-w-full [overflow-wrap:anywhere]">
          <SkillName skill={row.original} page={table.getState().pagination.pageIndex} />
          <p className="text-xs whitespace-normal font-mono text-muted-foreground">
            {row.original.slug}
            {row.original.version ? ` · v${row.original.version}` : ''}
          </p>
        </div>
      ),
    },
    {
      accessorKey: 'kind',
      header: t('columns.kind'),
      cell: ({ row }) => (
        <Badge variant="secondary" className="text-xs">
          {t(`typeFilter.${row.original.kind}`)}
        </Badge>
      ),
    },
    {
      id: 'status',
      header: t('columns.status'),
      enableSorting: false,
      cell: ({ row }) => {
        const status = skillListStatus(row.original)
        return (
          <div className="flex flex-wrap items-center gap-1">
            {status ? (
              <StatusChip
                variant={
                  status === 'evaluation_failed'
                    ? 'error'
                    : status === 'needs_credentials'
                      ? 'auth_needed'
                      : status === 'needs_rerun'
                        ? 'degraded'
                        : status === 'published'
                          ? 'active'
                          : 'unknown'
                }
                label={t('stateFilter.' + status)}
              />
            ) : (
              <SkillHealthBadge health={visibleSkillHealth(row.original)} />
            )}
            <OriginBadge summary={row.original.origin_summary} preferLocalizedKind />
          </div>
        )
      },
    },
    {
      id: 'evaluation',
      header: t('columns.evaluation'),
      accessorFn: (skill) => skill.latest_evaluation_summary?.pass_rate ?? -1,
      cell: ({ row }) => (
        <SkillEvaluationSummaryBadge summary={row.original.latest_evaluation_summary} />
      ),
    },
    {
      accessorKey: 'used_by_count',
      header: t('columns.agents'),
      cell: ({ row }) => (
        <span className="text-sm tabular-nums">
          {t('agentsCount', { count: row.original.used_by_count })}
        </span>
      ),
    },
    {
      accessorKey: 'updated_at',
      header: t('columns.updatedAt'),
      cell: ({ row }) => (
        <span className="text-xs text-muted-foreground">
          {formatDisplayDate(row.original.updated_at, { locale, fallback: '' })}
        </span>
      ),
    },
    {
      id: 'actions',
      header: '',
      enableSorting: false,
      cell: ({ row }) => actions(row.original),
    },
  ]
}
