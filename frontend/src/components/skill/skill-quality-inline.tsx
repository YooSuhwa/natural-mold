'use client'

import { useTranslations } from 'next-intl'

import { visibleSkillHealth } from '@/lib/skill-state-filters'
import type { Skill } from '@/lib/types/skill'

import { SkillEvaluationSummaryBadge } from './skill-evaluation-summary-badge'
import { SkillHealthBadge } from './skill-health-badge'

export function SkillQualityInline({
  skill,
  compact,
}: {
  readonly skill: Skill
  readonly compact?: boolean
}) {
  const t = useTranslations('skill.detailDialog.evaluation.agent')
  const health = visibleSkillHealth(skill)
  const summary = skill.latest_evaluation_summary
  if (!health && !summary) return null

  const status = summary?.status
  const repeatedHealth =
    compact &&
    ((health?.state === 'needs_evaluation' && status === 'missing') ||
      (health?.state === 'needs_rerun' && status === 'stale') ||
      (health?.state === 'evaluation_failed' && status === 'failed') ||
      (health?.state === 'evaluation_running' &&
        (status === 'queued' || status === 'running' || status === 'grading')))

  return (
    <>
      {!repeatedHealth && <SkillHealthBadge health={health} />}
      {compact && summary ? (
        <span
          role="group"
          aria-label={t('answer')}
          className="inline-flex flex-wrap items-center gap-1.5"
        >
          <span className="text-xs text-muted-foreground">{t('answer')}</span>
          <SkillEvaluationSummaryBadge summary={summary} />
        </span>
      ) : (
        <SkillEvaluationSummaryBadge summary={summary} />
      )}
    </>
  )
}
