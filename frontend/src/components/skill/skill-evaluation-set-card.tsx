'use client'

import { useRef, useState } from 'react'
import { CircleStop, KeyRound, RefreshCw } from 'lucide-react'
import { useTranslations } from 'next-intl'

import { Button } from '@/components/ui/button'
import { cn } from '@/lib/utils'
import {
  useCancelSkillEvaluationRun,
  useCreateSkillEvaluationRun,
  useEstimateSkillEvaluationRun,
} from '@/lib/hooks/use-skill-evaluations'
import type {
  SkillEvaluationRun,
  SkillEvaluationRunEstimate,
  SkillEvaluationRunStatus,
  SkillEvaluationSet,
  SkillLatestEvaluationSummary,
} from '@/lib/types/skill-evaluation'

import { CaseEditor } from './skill-case-editor'
import { SkillEvaluationEstimateDialog } from './skill-evaluation-estimate-dialog'
import { SkillEvaluationSummaryBadge } from './skill-evaluation-summary-badge'

const CANCELLABLE_RUN_STATUS: Record<SkillEvaluationRunStatus, boolean> = {
  queued: true,
  running: true,
  grading: true,
  completed: false,
  failed: false,
  cancelled: false,
}

type SkillEvaluationSetCardProps = {
  readonly evaluationMode?: 'quoted' | 'disabled'
  readonly slug?: string
  readonly canEdit?: boolean
  readonly currentSkillContentHash?: string | null
  readonly needsCredentialSetup: boolean
  readonly onOpenCredentials: () => void
  readonly onSelect: () => void
  readonly selected: boolean
  readonly set: SkillEvaluationSet
  readonly skillId: string
}

function runIsStale(run: SkillEvaluationRun, currentSkillContentHash?: string | null): boolean {
  return Boolean(
    currentSkillContentHash &&
    run.skill_content_hash &&
    run.skill_content_hash !== currentSkillContentHash,
  )
}

function latestSummary(
  set: SkillEvaluationSet,
  currentSkillContentHash?: string | null,
): SkillLatestEvaluationSummary {
  const latestRun = set.latest_run
  if (!latestRun) return { status: 'missing' }

  return {
    status: runIsStale(latestRun, currentSkillContentHash) ? 'stale' : latestRun.status,
    latest_run_id: latestRun.id,
    evaluation_set_id: set.id,
    pass_rate:
      typeof latestRun.summary?.pass_rate === 'number' ? latestRun.summary.pass_rate : null,
    skill_content_hash: latestRun.skill_content_hash ?? null,
    created_at: latestRun.created_at,
    completed_at: latestRun.completed_at ?? null,
  }
}

export function SkillEvaluationSetCard({
  evaluationMode,
  slug,
  canEdit,
  currentSkillContentHash,
  needsCredentialSetup,
  onOpenCredentials,
  onSelect,
  selected,
  set,
  skillId,
}: SkillEvaluationSetCardProps) {
  const t = useTranslations('skill.detailDialog.evaluation')
  const intro = useTranslations('skill.intake')
  const [settings, change] = useState({
    repeats: 1,
    trigger_only: false,
    trigger_enabled: false,
    grader_model_id: 'text_primary',
  })
  const quoted = evaluationMode === 'quoted'
  const runAgain = useCreateSkillEvaluationRun(skillId, set.id)
  const estimateRun = useEstimateSkillEvaluationRun(skillId, set.id)
  const cancelRun = useCancelSkillEvaluationRun(skillId, set.id)
  const [estimate, setEstimate] = useState<SkillEvaluationRunEstimate | null>(null)
  const [estimateOpen, setEstimateOpen] = useState(false)
  const [generating, setGenerating] = useState(false)
  const [baselineComparison, setBaselineComparison] = useState(true)
  const estimateRequestId = useRef(0)
  const latestRun = set.latest_run
  const canCancel = latestRun ? CANCELLABLE_RUN_STATUS[latestRun.status] : false
  const isMutating = runAgain.isPending || estimateRun.isPending || cancelRun.isPending

  function requestOptions(next: boolean, proposal: boolean) {
    return {
      ...settings,
      version: 2 as const,
      baseline_comparison: next,
      ...(proposal
        ? { generate_cases: true, trigger_only: false, repeats: 1, trigger_enabled: false }
        : {}),
    }
  }
  function requestEstimate(next: boolean, openOnSuccess: boolean, proposal = false): void {
    const requestId = (estimateRequestId.current += 1)
    estimateRun.mutate(quoted ? requestOptions(next, proposal) : next, {
      onSuccess: (nextEstimate) => {
        if (requestId !== estimateRequestId.current) return
        setGenerating(proposal)
        setEstimate(nextEstimate)
        if (openOnSuccess) setEstimateOpen(true)
      },
    })
  }

  function requestRunAgain(): void {
    setBaselineComparison(!settings.trigger_only)
    requestEstimate(!settings.trigger_only, true)
  }

  function handleBaselineComparisonChange(next: boolean): void {
    setBaselineComparison(next)
    requestEstimate(next, false)
  }

  function confirmRunAgain(): void {
    if (quoted && (!estimate?.quote_id || estimateRun.isError)) return
    runAgain.mutate(
      quoted
        ? {
            ...requestOptions(baselineComparison, generating),
            quote_id: estimate?.quote_id,
            budget_usd: estimate?.maximum_usd,
            expires_at: estimate?.expires_at,
            paid_consent: true,
            external_consent: true,
          }
        : baselineComparison,
      {
        onSuccess: () => setEstimateOpen(false),
      },
    )
  }

  return (
    <article
      className={cn(
        'rounded-lg border border-border/70 p-3',
        selected ? 'border-primary-strong/60 bg-primary-strong/5' : null,
      )}
    >
      <button
        type="button"
        className="block w-full text-left"
        aria-label={t('selectSet', { name: set.name })}
        onClick={onSelect}
      >
        <div className="flex items-start justify-between gap-3">
          <div className="min-w-0">
            <h3 className="truncate text-sm font-semibold">{set.name}</h3>
            {set.description ? (
              <p className="mt-1 line-clamp-2 text-xs text-muted-foreground">{set.description}</p>
            ) : null}
          </div>
          <SkillEvaluationSummaryBadge summary={latestSummary(set, currentSkillContentHash)} />
        </div>
      </button>
      <div className="mt-3 flex flex-wrap items-center justify-between gap-2">
        <p className="text-xs text-muted-foreground">
          {t('caseCount', { count: set.evals.length })}
        </p>
        {canCancel && latestRun ? (
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={isMutating}
            aria-label={t('cancelRunFor', { name: set.name })}
            onClick={() =>
              cancelRun.mutate({
                runId: latestRun.id,
                data: { reason: 'user_requested' },
              })
            }
          >
            <CircleStop aria-hidden="true" />
            {cancelRun.isPending ? t('cancelPending') : t('cancelRun')}
          </Button>
        ) : needsCredentialSetup && (!evaluationMode || canEdit) ? (
          <Button
            type="button"
            variant="outline"
            size="sm"
            aria-label={t('connectCredentialsFor', { name: set.name })}
            onClick={onOpenCredentials}
          >
            <KeyRound aria-hidden="true" />
            {t('connectCredentials')}
          </Button>
        ) : (
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={isMutating || evaluationMode === 'disabled'}
            aria-label={t('runAgainFor', { name: set.name })}
            onClick={requestRunAgain}
          >
            <RefreshCw aria-hidden="true" />
            {estimateRun.isPending ? t('estimatePending') : t('runAgain')}
          </Button>
        )}
      </div>
      {canEdit && <CaseEditor set={set} slug={slug} skillId={skillId} />}
      {quoted && (
        <div className="mt-3 grid gap-2 text-body">
          <label className="flex flex-wrap items-center gap-2">
            {intro('repeats')}
            <select
              className="min-h-11 rounded-md border bg-background px-2"
              value={settings.repeats}
              onChange={(e) => change({ ...settings, repeats: Number(e.target.value) })}
              disabled={isMutating || settings.trigger_only}
            >
              {[1, 2, 3, 4, 5].map((n) => (
                <option key={n}>{n}</option>
              ))}
            </select>
          </label>
          <label className="flex flex-wrap items-center gap-2">
            {intro('model')}
            <select
              className="min-h-11 rounded-md border bg-background px-2"
              value={settings.grader_model_id}
              onChange={(e) => change({ ...settings, grader_model_id: e.target.value })}
              disabled={isMutating}
            >
              <option value="text_primary">{intro('primary')}</option>
              <option value="text_fallback">{intro('fallback')}</option>
            </select>
          </label>
          <label className="flex min-h-11 items-center gap-2">
            <input
              aria-label={intro('trigger')}
              type="checkbox"
              checked={settings.trigger_enabled}
              disabled={isMutating || settings.trigger_only}
              onChange={(e) => change({ ...settings, trigger_enabled: e.target.checked })}
            />
            {intro('trigger')}
          </label>
          <label className="flex min-h-11 items-center gap-2">
            <input
              type="checkbox"
              aria-label={intro('triggerOnly')}
              checked={settings.trigger_only}
              disabled={isMutating}
              onChange={(e) =>
                change({
                  ...settings,
                  trigger_only: e.target.checked,
                  trigger_enabled: true,
                  repeats: 1,
                })
              }
            />
            {intro('triggerOnly')}
          </label>
          {canEdit && (
            <Button
              variant="outline"
              disabled={isMutating || canCancel}
              onClick={() => {
                setBaselineComparison(false)
                requestEstimate(false, true, true)
              }}
            >
              {intro('generate')}
            </Button>
          )}
          {(estimateRun.isError || runAgain.isError) && <p role="alert">{intro('quoteError')}</p>}
        </div>
      )}
      <SkillEvaluationEstimateDialog
        key={estimate?.quote_id}
        generating={generating}
        triggerOnly={settings.trigger_only && !generating}
        quoted={quoted}
        failed={estimateRun.isError}
        open={estimateOpen}
        setName={set.name}
        estimate={estimate}
        isPending={runAgain.isPending}
        isEstimating={estimateRun.isPending}
        baselineComparison={baselineComparison}
        onBaselineComparisonChange={handleBaselineComparisonChange}
        onOpenChange={setEstimateOpen}
        onConfirm={confirmRunAgain}
      />
    </article>
  )
}
