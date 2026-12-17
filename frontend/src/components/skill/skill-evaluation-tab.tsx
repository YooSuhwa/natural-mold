'use client'

import { useMemo, useState } from 'react'
import { useTranslations } from 'next-intl'

import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import {
  useInvalidateSkillMetricsOnRunCompletion,
  useSkillEvaluationRuns,
  useSkillEvaluationSets,
} from '@/lib/hooks/use-skill-evaluations'
import type { SkillEvaluationRun, SkillEvaluationSet } from '@/lib/types/skill-evaluation'

import { SkillEvaluationRunDetail } from './skill-evaluation-run-detail'
import { CaseEditor } from './skill-case-editor'
import { SkillEvaluationSetCard } from './skill-evaluation-set-card'
import { SkillFeedbackCard } from './skill-feedback-card'
import { SkillUsageSummaryCard } from './skill-usage-summary-card'
import { SkillVersionPassRatePanel } from './skill-version-pass-rate-panel'

type SkillEvaluationTabProps = {
  readonly evaluationMode?: 'quoted' | 'disabled'
  readonly canEdit?: boolean
  readonly slug?: string
  readonly currentSkillContentHash?: string | null
  readonly needsCredentialSetup?: boolean
  readonly onOpenCredentials?: () => void
  readonly skillContentHash?: string | null
  readonly skillId: string
}

function sortRunsNewestFirst(runs: readonly SkillEvaluationRun[]): readonly SkillEvaluationRun[] {
  return [...runs].sort((a, b) => b.created_at.localeCompare(a.created_at))
}

function firstRunForSet(set: SkillEvaluationSet | null): SkillEvaluationRun | null {
  return set?.latest_run ?? null
}

function noop(): void {}

export function SkillEvaluationTab({
  evaluationMode,
  canEdit,
  slug,
  currentSkillContentHash,
  needsCredentialSetup = false,
  onOpenCredentials = noop,
  skillContentHash,
  skillId,
}: SkillEvaluationTabProps) {
  const t = useTranslations('skill.detailDialog.evaluation')
  const { data: sets, isLoading } = useSkillEvaluationSets(skillId)
  const evaluationSets = useMemo(() => sets ?? [], [sets])
  const [selectedSetId, setSelectedSetId] = useState<string | null>(null)
  const [selectedRunId, setSelectedRunId] = useState<string | null>(null)
  const selectedSet =
    evaluationSets.find((set) => set.id === selectedSetId) ?? evaluationSets[0] ?? null
  const runsQuery = useSkillEvaluationRuns(skillId, selectedSet?.id ?? null)
  const runFallback = firstRunForSet(selectedSet)
  const runs = useMemo(
    () => sortRunsNewestFirst(runsQuery.data ?? (runFallback ? [runFallback] : [])),
    [runFallback, runsQuery.data],
  )
  const selectedRun = runs.find((run) => run.id === selectedRunId) ?? runs[0] ?? runFallback
  useInvalidateSkillMetricsOnRunCompletion(skillId, runsQuery.data)
  const resolvedContentHash = currentSkillContentHash ?? skillContentHash ?? null

  function selectSet(setId: string): void {
    setSelectedSetId(setId)
    setSelectedRunId(null)
  }

  if (isLoading) {
    return <Skeleton className="h-32 w-full rounded-lg" />
  }

  if (evaluationSets.length === 0) {
    return (
      <div className="space-y-4">
        {canEdit && <CaseEditor skillId={skillId} slug={slug} />}
        <div className="grid gap-4 lg:grid-cols-2">
          <SkillUsageSummaryCard skillId={skillId} />
          <SkillFeedbackCard skillId={skillId} />
        </div>
        <div className="rounded-lg border border-dashed p-6 text-center">
          <p className="text-sm font-medium">{t('emptyTitle')}</p>
          <p className="mt-1 text-xs text-muted-foreground">{t('emptyDescription')}</p>
        </div>
      </div>
    )
  }

  return (
    <div className="space-y-4">
      {canEdit && <CaseEditor skillId={skillId} slug={slug} />}
      <div className="grid gap-4 lg:grid-cols-2">
        <SkillUsageSummaryCard skillId={skillId} />
        <SkillFeedbackCard skillId={skillId} />
      </div>
      <SkillVersionPassRatePanel skillId={skillId} />
      <div className="grid gap-4 lg:grid-cols-[minmax(0,0.9fr)_minmax(20rem,1fr)]">
        <div className="space-y-4">
          <div className="space-y-3">
            {evaluationSets.map((set) => (
              <SkillEvaluationSetCard
                evaluationMode={evaluationMode}
                slug={slug}
                canEdit={canEdit}
                key={set.id}
                currentSkillContentHash={resolvedContentHash}
                needsCredentialSetup={needsCredentialSetup}
                onOpenCredentials={onOpenCredentials}
                onSelect={() => selectSet(set.id)}
                selected={selectedSet?.id === set.id}
                set={set}
                skillId={skillId}
              />
            ))}
          </div>
          <section className="rounded-lg border border-border/70 p-3">
            <h3 className="text-sm font-semibold">{t('runHistoryTitle')}</h3>
            {runsQuery.isLoading ? (
              <Skeleton className="mt-3 h-20 w-full rounded-lg" />
            ) : runs.length === 0 ? (
              <p className="mt-2 text-xs text-muted-foreground">{t('noRunHistory')}</p>
            ) : (
              <div className="mt-3 space-y-2">
                {runs.map((run) => (
                  <Button
                    key={run.id}
                    type="button"
                    variant={selectedRun?.id === run.id ? 'secondary' : 'outline'}
                    size="sm"
                    className="w-full justify-start font-mono"
                    aria-label={t('viewRun', { id: run.id })}
                    onClick={() => setSelectedRunId(run.id)}
                  >
                    {run.id}
                  </Button>
                ))}
              </div>
            )}
          </section>
        </div>
        {selectedRun?.summary?.status === 'proposal' && selectedRun.case_results && canEdit ? (
          <CaseEditor
            key={selectedRun.id}
            skillId={skillId}
            slug={slug}
            proposals={selectedRun.case_results}
          />
        ) : (
          <SkillEvaluationRunDetail
            currentSkillContentHash={resolvedContentHash}
            isLoading={runsQuery.isLoading}
            run={selectedRun}
            skillId={skillId}
          />
        )}
      </div>
    </div>
  )
}
