'use client'

import { useMemo } from 'react'
import { isLosslessNumber } from 'lossless-json'
import { useTranslations } from 'next-intl'

import { Skeleton } from '@/components/ui/skeleton'
import { useSkillEvaluationCaseFeedback } from '@/lib/hooks/use-skill-evaluations'
import { formatDisplayNumber, formatDisplayUsd } from '@/lib/utils/display-format'
import type { JsonObject, JsonValue } from '@/lib/types/json'
import type {
  SkillCaseFeedback,
  SkillCaseValue,
  SkillEvaluationRun,
} from '@/lib/types/skill-evaluation'

import {
  evaluationCostState,
  evaluationFailure,
  useEvaluationFailure,
} from './skill-evaluation-messages'
import { SkillEvaluationReasons } from './skill-evaluation-reasons'
import { AnswerChecks } from './skill-evaluation-measurements'
import { SkillBenchmarkPanel } from './skill-benchmark-panel'
import { isCaseRecord } from '@/lib/skill-case-draft'
import { SkillCaseFeedbackControls } from './skill-case-feedback-controls'

type SkillEvaluationRunDetailProps = {
  readonly canEdit?: boolean
  readonly currentSkillContentHash?: string | null
  readonly isLoading?: boolean
  readonly cases?: readonly SkillCaseValue[]
  readonly run: SkillEvaluationRun | null
  readonly skillId?: string | null
}

function normalizedRate(value: number): number {
  const percent = value <= 1 ? value * 100 : value
  return Math.max(0, Math.min(100, Math.round(percent)))
}

function fixedSecondsFromMs(value: number): string {
  const seconds = value / 1000
  return seconds.toFixed(Number.isInteger(seconds) ? 0 : 1)
}

function numberValue(record: Readonly<Record<string, JsonValue>> | null | undefined, key: string) {
  const value = record?.[key]
  return typeof value === 'number' ? value : null
}

function textValue(value: SkillCaseValue | undefined): string | null {
  if (isLosslessNumber(value)) return value.toString()
  if (typeof value === 'string' && value.trim().length > 0) return value
  if (typeof value === 'number' || typeof value === 'boolean') return String(value)
  return null
}

function jsonPreview(value: JsonValue | undefined): string | null {
  const text = textValue(value)
  if (text) return text
  if (value === undefined || value === null) return null
  return JSON.stringify(value)
}

function jsonRecord(value: JsonValue): JsonObject | null {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null
  return value as JsonObject
}

function metricItems(run: SkillEvaluationRun, t: ReturnType<typeof useTranslations>) {
  const passRate = numberValue(run.summary, 'pass_rate')
  const triggerAccuracy = numberValue(run.summary, 'trigger_accuracy')
  const averageDurationMs =
    typeof run.benchmark?.with_average_duration_ms === 'number'
      ? null
      : numberValue(run.summary, 'average_duration_ms')
  const tokenDelta =
    run.benchmark?.baseline_skipped === true ||
    typeof run.benchmark?.requested === 'number' ||
    typeof run.benchmark?.token_pairs === 'number' ||
    typeof run.benchmark?.without_skill_pass_rate === 'number'
      ? null
      : numberValue(run.summary, 'token_delta')

  return [
    passRate === null ? null : t('metric.passRate', { rate: normalizedRate(passRate) }),
    triggerAccuracy === null
      ? null
      : t('metric.triggerAccuracy', { rate: normalizedRate(triggerAccuracy) }),
    averageDurationMs === null
      ? null
      : t('metric.averageDuration', { seconds: fixedSecondsFromMs(averageDurationMs) }),
    tokenDelta === null ? null : t('metric.tokenDelta', { count: tokenDelta }),
  ].filter((item): item is string => item !== null)
}

function runIsStale(run: SkillEvaluationRun, currentSkillContentHash?: string | null): boolean {
  return Boolean(
    currentSkillContentHash &&
    run.skill_content_hash &&
    run.skill_content_hash !== currentSkillContentHash,
  )
}

function usageItems(run: SkillEvaluationRun, t: ReturnType<typeof useTranslations>) {
  const usage = run.usage
  if (!usage?.measured) return []
  const tokens = (usage.tokens_in ?? 0) + (usage.tokens_out ?? 0)
  const tokensUnknown = usage.tokens_measured === false
  const lines = [
    usage.model_calls != null && t('usageLine.modelCalls', { count: usage.model_calls }),
    tokensUnknown
      ? t('usageLine.tokensUnknown')
      : t('usageLine.tokens', { count: formatDisplayNumber(tokens) }),
  ].filter(Boolean)
  const amount = usage.exact_cost_usd ?? usage.cost_usd
  if (amount != null) {
    lines.push(
      t('usageLine.cost', {
        value: formatDisplayUsd(Number(amount), { maximumFractionDigits: 8 }),
      }),
    )
  } else if (evaluationFailure(run) === 'provider_unknown') {
    if (evaluationCostState(run) === 'pending') lines.push(t('agent.costPending'))
  } else {
    lines.push(t('usageLine.costUnknown'))
  }
  return lines
}

export function SkillEvaluationRunDetail({
  currentSkillContentHash,
  canEdit,
  cases,
  isLoading = false,
  run,
  skillId = null,
}: SkillEvaluationRunDetailProps) {
  const t = useTranslations('skill.detailDialog.evaluation')
  const intro = useTranslations('skill.intake')
  const failure = useEvaluationFailure()
  const feedbackEnabled = Boolean(canEdit !== false && skillId && run && run.status === 'completed')
  const { data: caseFeedback } = useSkillEvaluationCaseFeedback(
    feedbackEnabled ? skillId : null,
    feedbackEnabled ? (run?.evaluation_set_id ?? null) : null,
    feedbackEnabled ? (run?.id ?? null) : null,
  )
  const feedbackByCase = useMemo(() => {
    const map = new Map<number, SkillCaseFeedback>()
    for (const item of caseFeedback ?? []) {
      map.set(item.case_index, item)
    }
    return map
  }, [caseFeedback])

  if (isLoading) {
    return <Skeleton className="h-48 w-full rounded-lg" />
  }

  if (!run) {
    return (
      <section className="rounded-lg border border-dashed p-6 text-center text-sm text-muted-foreground">
        {t('noRunDetail')}
      </section>
    )
  }

  const cause = failure(run)
  const metrics = metricItems(run, t)
  const usageLines = usageItems(run, t)
  const caseResults = run.case_results ?? []

  return (
    <section className="min-w-0 rounded-lg border border-border/70 p-4 [overflow-wrap:anywhere]">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h3 className="text-sm font-semibold">{t('detailTitle')}</h3>
          <p className="mt-1 font-mono text-xs text-muted-foreground">{run.id}</p>
        </div>
        <span className="text-xs text-muted-foreground">
          {runIsStale(run, currentSkillContentHash) ? t('staleRun') : t(`status.${run.status}`)}
        </span>
      </div>

      {(['target_recall', 'false_positive_rate', 'selection_errors'] as const).map((key) => {
        const value = numberValue(run.summary, key)
        return value === null ? null : (
          <p key={key} className="text-body">
            {intro(key, {
              value:
                key === 'target_recall' || key === 'false_positive_rate'
                  ? normalizedRate(value)
                  : value,
            })}
          </p>
        )
      })}
      {metrics.length > 0 ? (
        <dl className="mt-4 grid gap-2 sm:grid-cols-2">
          {metrics.map((metric) => (
            <div key={metric} className="rounded-lg bg-muted/40 p-2 text-xs font-medium">
              {metric}
            </div>
          ))}
        </dl>
      ) : null}

      <SkillBenchmarkPanel run={run} />

      {usageLines.length > 0 ? (
        <div className="mt-4" data-testid="run-usage-line">
          <h4 className="text-xs text-muted-foreground">{t('usageLine.title')}</h4>
          <p className="mt-2 text-xs">{usageLines.join(' · ')}</p>
        </div>
      ) : null}

      {cause ? (
        <div className="mt-4 rounded-lg border border-status-danger-text bg-status-danger-bg p-3 text-status-danger-text">
          <h4 className="text-caption">{t('errorTitle')}</h4>
          <p className="mt-2 text-caption break-keep">{cause}</p>
        </div>
      ) : null}

      <div className="mt-4">
        <h4 className="text-xs text-muted-foreground">{t('caseResultsTitle')}</h4>
        {caseResults.length === 0 ? (
          <p className="mt-2 text-xs text-muted-foreground">{t('noCaseResults')}</p>
        ) : (
          <div className="mt-2 space-y-2">
            {caseResults.map((item, index) => {
              const record = jsonRecord(item)
              const caseIndex = typeof record?.case_index === 'number' ? record.case_index : index
              const title = textValue(record?.name) ?? t('caseTitle', { number: caseIndex + 1 })
              const original = cases?.[caseIndex]
              const query = isCaseRecord(original) ? original : null
              const input = textValue(query?.input ?? query?.prompt ?? original)
              const expected = textValue(query?.expected ?? query?.expected_output)
              const status = textValue(record?.status)
              const evidence = jsonPreview(record?.evidence)
              return (
                <article
                  key={`${run.id}-${index}`}
                  className="rounded-lg border border-border/60 p-3"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <h5 className="text-xs font-semibold">{title}</h5>
                    {status ? (
                      <span className="text-xs text-muted-foreground">{status}</span>
                    ) : null}
                  </div>
                  {input && (
                    <p className="mt-2 whitespace-pre-wrap break-words text-body">
                      {intro('input')} · {input}
                    </p>
                  )}
                  {expected && (
                    <p className="mt-2 whitespace-pre-wrap break-words text-body">
                      {intro('expected')} · {expected}
                    </p>
                  )}
                  {typeof record?.trigger_accuracy === 'number' && (
                    <p className="mt-2 text-body">
                      {t('metric.triggerAccuracy', {
                        rate: normalizedRate(record.trigger_accuracy),
                      })}
                    </p>
                  )}
                  {typeof record?.pass_rate === 'number' && (
                    <p className="mt-2 text-body">
                      {t('metric.passRate', { rate: normalizedRate(record.pass_rate) })}
                    </p>
                  )}
                  {record && <AnswerChecks result={record} />}
                  {canEdit === true &&
                    run.status === 'completed' &&
                    record &&
                    run.summary?.status !== 'proposal' && (
                      <SkillEvaluationReasons
                        run={run}
                        caseIndex={caseIndex}
                        hasRepeats={
                          Array.isArray(record.with_skill) || Array.isArray(record.without_skill)
                        }
                      />
                    )}
                  {evidence ? (
                    <p className="mt-1 line-clamp-3 text-xs text-muted-foreground">{evidence}</p>
                  ) : null}
                  {feedbackEnabled && skillId ? (
                    <SkillCaseFeedbackControls
                      skillId={skillId}
                      evaluationSetId={run.evaluation_set_id}
                      runId={run.id}
                      caseIndex={caseIndex}
                      mine={feedbackByCase.get(caseIndex) ?? null}
                    />
                  ) : null}
                </article>
              )
            })}
          </div>
        )}
      </div>
    </section>
  )
}
