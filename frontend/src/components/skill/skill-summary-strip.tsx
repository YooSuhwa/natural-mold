'use client'

import { Badge } from '@/components/ui/badge'
import type { Skill } from '@/lib/types/skill'

import { SkillQualityInline } from './skill-quality-inline'

export function SkillSummaryStrip({ skill }: { readonly skill: Skill }) {
  return (
    <div className="flex flex-wrap items-center justify-end gap-1.5">
      <SkillQualityInline skill={skill} compact />
      {skill.version ? (
        <Badge variant="secondary" className="text-xs">
          v{skill.version}
        </Badge>
      ) : null}
    </div>
  )
}
