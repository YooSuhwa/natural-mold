'use client'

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
  if (!skill.health && !skill.latest_evaluation_summary) return null

  const cancelled = skill.latest_evaluation_summary?.status === 'cancelled'
  const redundantFailure = cancelled && skill.health?.state === 'evaluation_failed'
  const redundantMissing =
    compact &&
    skill.health?.state === 'needs_evaluation' &&
    skill.latest_evaluation_summary?.status === 'missing'

  return (
    <>
      {!redundantFailure && <SkillHealthBadge health={skill.health} />}
      {!redundantMissing && (
        <SkillEvaluationSummaryBadge summary={skill.latest_evaluation_summary} />
      )}
    </>
  )
}
