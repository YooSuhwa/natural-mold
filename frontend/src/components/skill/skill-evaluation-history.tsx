'use client'

import { useLocale, useTranslations } from 'next-intl'

import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import type { SkillEvaluationKind, SkillEvaluationRun } from '@/lib/types/skill-evaluation'
import { formatDisplayDateTime } from '@/lib/utils/display-format'
import { formatSessionTime } from '@/lib/utils/format-relative-time'

import { evaluationFailure, useEvaluationMessage } from './skill-evaluation-messages'

export function EvaluationHistory({
  kind,
  legacy,
  runs,
  selected,
  isLoading,
  onSelect,
}: {
  readonly kind: SkillEvaluationKind
  readonly legacy: boolean
  readonly runs: readonly SkillEvaluationRun[]
  readonly selected: string | undefined
  readonly isLoading: boolean
  readonly onSelect: (kind: SkillEvaluationKind, runId?: string) => void
}) {
  const t = useTranslations('skill.detailDialog.evaluation')
  const a = useTranslations('skill.detailDialog.evaluation.agent')
  const message = useEvaluationMessage()
  const locale = useLocale()
  return (
    <section className="min-w-0 space-y-3 rounded-lg border border-border/70 p-3">
      <h3 className="text-sm font-semibold">{t('runHistoryTitle')}</h3>
      {!legacy && (
        <div role="group" aria-label={a('history')} className="flex flex-wrap gap-2">
          {(['answer', 'agent'] as const).map((item) => (
            <Button
              key={item}
              type="button"
              variant={kind === item ? 'secondary' : 'outline'}
              className="h-auto min-h-11 max-w-full whitespace-normal"
              aria-pressed={kind === item}
              data-testid={`history-kind-${item}`}
              onClick={() => onSelect(item)}
            >
              {a(item === 'agent' ? 'agentHistory' : 'answerHistory')}
            </Button>
          ))}
        </div>
      )}
      {isLoading ? (
        <Skeleton className="h-20 w-full rounded-lg" />
      ) : runs.length === 0 ? (
        <p className="text-xs text-muted-foreground">{t('noRunHistory')}</p>
      ) : (
        <ul className="space-y-2">
          {runs.map((run) => {
            const cause = evaluationFailure(run)
            const label = a('historyLabel', {
              method: a(run.kind === 'agent' ? 'run' : 'answer'),
              status: t(`status.${run.status}`),
              date:
                run.kind === 'agent'
                  ? a('updatedAt', {
                      time: formatDisplayDateTime(run.updated_at, {
                        locale,
                        format: { dateStyle: 'medium', timeStyle: 'medium' },
                      }),
                    })
                  : formatSessionTime(run.created_at, locale).long,
            })
            return (
              <li key={run.id}>
                <Button
                  type="button"
                  variant={selected === run.id ? 'secondary' : 'outline'}
                  className="grid h-auto min-h-11 w-full justify-start gap-1 py-2 text-left whitespace-normal [overflow-wrap:anywhere]"
                  aria-label={legacy ? t('viewRun', { id: run.id }) : undefined}
                  aria-pressed={selected === run.id}
                  data-testid={`evaluation-history-${run.id}`}
                  onClick={() => onSelect(kind, run.id)}
                >
                  <span>{label}</span>
                  <span className="font-mono text-caption text-muted-foreground">
                    {run.id.slice(0, 8)}
                  </span>
                  {cause && (
                    <span className="text-caption text-status-danger-text">{message(cause)}</span>
                  )}
                </Button>
              </li>
            )
          })}
        </ul>
      )}
    </section>
  )
}
