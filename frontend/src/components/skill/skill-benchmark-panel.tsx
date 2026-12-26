'use client'

import { useLocale, useTranslations } from 'next-intl'

import { Badge } from '@/components/ui/badge'
import { formatDisplayNumber } from '@/lib/utils/display-format'
import type { JsonValue } from '@/lib/types/json'
import type { SkillEvaluationRun } from '@/lib/types/skill-evaluation'

import { ComparisonIntervals } from './skill-evaluation-measurements'
import { SkillMetricBarList, type SkillMetricBarRow } from './skill-metric-bar-list'

function numberOrNull(value: JsonValue | undefined): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null
}

function ratio(value: number): number {
  return Math.max(-1, Math.min(1, Math.abs(value) <= 1 ? value : value / 100))
}

const statuses = ['improved', 'worse', 'similar', 'insufficient', 'unavailable'] as const

export function SkillBenchmarkPanel({ run }: { readonly run: SkillEvaluationRun }) {
  const t = useTranslations('skill.detailDialog.evaluation.abBenchmark')
  const intro = useTranslations('skill.intake')
  const agent = useTranslations('skill.detailDialog.evaluation.agent')
  const locale = useLocale()
  const benchmark = run.benchmark
  const missing = numberOrNull(run.summary?.missing_grades)
  if (!benchmark)
    return missing === null ? null : <p>{intro('missing_grades', { value: missing })}</p>

  const valid = numberOrNull(benchmark.valid)
  const total = numberOrNull(benchmark.requested)
  const status = run.kind === 'agent' ? null : statuses.find((value) => value === benchmark.status)
  const hasPerformancePairs = [
    'duration_pairs',
    'duration_missing_pairs',
    'token_pairs',
    'token_missing_pairs',
  ].some((key) => (numberOrNull(benchmark[key]) ?? 0) > 0)
  const skipped =
    benchmark.baseline_skipped === true ||
    (total === 0 && benchmark.baseline_skipped !== false && !hasPerformancePairs)
  const withRate = numberOrNull(benchmark.with_rate) ?? numberOrNull(benchmark.with_skill_pass_rate)
  const withoutRate =
    numberOrNull(benchmark.without_rate) ?? numberOrNull(benchmark.without_skill_pass_rate)
  const lift = numberOrNull(benchmark.lift) ?? numberOrNull(benchmark.pass_rate_delta)
  const measured =
    benchmark.measured === true ||
    (benchmark.measured !== false && (valid !== null || run.usage?.measured === true))
  const fmt = (value: number) => formatDisplayNumber(value, { locale, maximumFractionDigits: 2 })
  const rows: SkillMetricBarRow[] = []
  const lines: string[] = []
  const deltas: string[] = []

  for (const arm of ['with', 'without'] as const) {
    if (skipped && arm === 'without') continue
    const label =
      run.kind === 'agent'
        ? agent(arm === 'with' ? 'with_skill' : 'without_skill')
        : t(arm === 'with' ? 'withSkill' : 'withoutSkill')
    const rate = arm === 'with' ? withRate : withoutRate
    if (rate !== null && valid !== 0) {
      rows.push({
        key: arm,
        label,
        ratio: ratio(rate),
        display: `${fmt(ratio(rate) * 100)}%`,
        tone: arm === 'with' ? 'primary' : 'baseline',
      })
    }
    const duration = numberOrNull(benchmark[`${arm}_average_duration_ms`])
    const tokens = numberOrNull(benchmark[`${arm}_average_tokens`])
    if (duration !== null) lines.push(t('averageDuration', { arm: label, count: fmt(duration) }))
    if (tokens !== null) lines.push(t('averageTokens', { arm: label, count: fmt(tokens) }))
  }

  if (!skipped) {
    if (
      valid !== null &&
      total !== null &&
      total > 0 &&
      (run.kind !== 'agent' || total === valid)
    ) {
      lines.push(
        missing === null
          ? intro('pairs', { valid, total })
          : t('validGrades', { valid, total, missing }),
      )
    }
    if (lift !== null && valid !== 0 && (valid !== null || withoutRate !== null)) {
      const value = ratio(lift) * 100
      const suffix = typeof benchmark.lift === 'number' ? (locale === 'ko' ? '%p' : ' pp') : '%'
      deltas.push(t('passRateDelta', { rate: `${value > 0 ? '+' : ''}${fmt(value)}${suffix}` }))
    }
    for (const metric of ['duration', 'token'] as const) {
      const pairs = numberOrNull(benchmark[`${metric}_pairs`])
      const absent = numberOrNull(benchmark[`${metric}_missing_pairs`])
      if (pairs !== null && absent !== null) {
        lines.push(
          t(metric === 'token' ? 'tokenPairs' : 'durationPairs', { valid: pairs, missing: absent }),
        )
      }
      const key = metric === 'token' ? 'token_delta' : 'duration_delta_ms'
      const delta = numberOrNull(run.summary?.[key]) ?? numberOrNull(benchmark[key])
      if (delta !== null && (pairs === null ? withoutRate !== null : pairs > 0)) {
        deltas.push(t(metric === 'token' ? 'tokenDelta' : 'durationDelta', { count: fmt(delta) }))
      }
    }
  }
  if (missing !== null && (skipped || valid === null || total === null)) {
    lines.push(intro('missing_grades', { value: missing }))
  }
  if (!rows.length && !lines.length && !deltas.length && !status) return null

  return (
    <div className="mt-4 min-w-0 space-y-2 text-caption" data-testid="skill-benchmark-panel">
      <div className="flex flex-wrap items-center gap-2">
        <h4 className="text-muted-foreground">{t('title')}</h4>
        {measured ? (
          <Badge variant="secondary" data-testid="benchmark-measured">
            {t('measured')}
          </Badge>
        ) : (
          <Badge variant="outline" data-testid="benchmark-estimated">
            {t('estimated')}
          </Badge>
        )}
        {skipped ? (
          <span>{t('baselineSkipped')}</span>
        ) : (
          total !== 0 && status && <strong>{intro(status)}</strong>
        )}
      </div>
      {rows.length > 0 && <SkillMetricBarList rows={rows} testId="skill-benchmark-bars" />}
      {lines.length > 0 && (
        <ul className="space-y-1">
          {lines.map((item) => (
            <li key={item}>{item}</li>
          ))}
        </ul>
      )}
      {deltas.length > 0 && (
        <div className="space-y-1">
          {deltas.map((item) => (
            <p key={item}>{item}</p>
          ))}
          <p className="text-muted-foreground">
            {run.kind === 'agent' ? agent('difference') : t('difference')}
          </p>
        </div>
      )}
      {!skipped && valid !== 0 && (
        <>
          <ComparisonIntervals benchmark={benchmark} />
          {benchmark.uncertain === true && <p>{intro('uncertain')}</p>}
        </>
      )}
    </div>
  )
}
