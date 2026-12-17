'use client'

import { Badge } from '@/components/ui/badge'
import type { Skill } from '@/lib/types/skill'

import { SkillEvaluationSummaryBadge } from './skill-evaluation-summary-badge'
import { SkillHealthBadge } from './skill-health-badge'

export function SkillSummaryStrip({ skill }: { readonly skill: Skill }) {
  return (
    <div className="flex flex-wrap items-center justify-end gap-1.5">
      <SkillHealthBadge health={skill.health} />
      {!(
        skill.health?.state === 'needs_evaluation' &&
        skill.latest_evaluation_summary?.status === 'missing'
      ) && <SkillEvaluationSummaryBadge summary={skill.latest_evaluation_summary} />}
      {skill.version ? (
        <Badge variant="secondary" className="text-xs">
          v{skill.version}
        </Badge>
      ) : null}
    </div>
  )
}
