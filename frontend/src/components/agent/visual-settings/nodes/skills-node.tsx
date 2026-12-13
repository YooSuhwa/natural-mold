'use client'

import { useState } from 'react'
import { Handle, Position } from '@xyflow/react'
import { PlusIcon, TrashIcon } from 'lucide-react'
import { useTranslations } from 'next-intl'

import { IconButton } from '@/components/shared/icon-button'
import { Button } from '@/components/ui/button'
import { ToolsSkillsDialog } from '../dialogs/tools-skills-dialog'
import type { Skill } from '@/lib/types'

export interface SkillsNodeData {
  allSkills: Skill[]
  selectedSkillIds: Set<string>
  onToggleSkill: (skillId: string) => void
  [key: string]: unknown
}

export function SkillsNode({ data }: { data: SkillsNodeData }) {
  const t = useTranslations('agent.visualSettings')
  const [dialogOpen, setDialogOpen] = useState(false)

  const { allSkills = [], selectedSkillIds, onToggleSkill } = data
  const skillIds = selectedSkillIds instanceof Set ? selectedSkillIds : new Set<string>()
  const selectedSkills = allSkills.filter((skill) => skillIds.has(skill.id))

  return (
    <>
      <Handle
        type="target"
        position={Position.Left}
        className="moldy-flow-handle moldy-flow-handle-skills"
      />
      <div className="moldy-flow-node nowheel w-56">
        <div className="flex items-center justify-between border-b px-3 py-2">
          <span className="text-xs font-semibold uppercase tracking-wider text-muted-foreground">
            {t('nodes.skills')}
          </span>
          <div className="flex items-center gap-0.5">
            <Button
              variant="ghost"
              size="icon-xs"
              aria-label={t('addSkillsDialog.title')}
              onClick={() => setDialogOpen(true)}
            >
              <PlusIcon className="size-3" />
            </Button>
            <Button variant="ghost" size="xs" disabled className="text-xs opacity-40">
              {t('skills.create')}
            </Button>
          </div>
        </div>

        <div className="px-1 py-1">
          {selectedSkills.length === 0 ? (
            <p className="px-2 py-2 text-xs text-muted-foreground">{t('skills.empty')}</p>
          ) : (
            <div className="max-h-40 overflow-y-auto">
              {selectedSkills.map((skill) => (
                <div
                  key={skill.id}
                  className="group flex items-center justify-between rounded-md px-2 py-1 hover:bg-muted/50"
                >
                  <span className="truncate text-xs">{skill.name}</span>
                  <IconButton
                    size="icon-sm"
                    onClick={() => onToggleSkill(skill.id)}
                    className="shrink-0 text-muted-foreground hover:text-destructive pointer-coarse:size-11"
                    label={t('skills.remove') + ' · ' + skill.name}
                  >
                    <TrashIcon className="size-3" />
                  </IconButton>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>

      <ToolsSkillsDialog
        open={dialogOpen}
        onOpenChange={setDialogOpen}
        allTools={[]}
        selectedToolIds={new Set()}
        onToggleTool={() => {}}
        selectedMcpToolIds={new Set()}
        onToggleMcpTool={() => {}}
        allSkills={allSkills}
        selectedSkillIds={skillIds}
        onToggleSkill={onToggleSkill}
        defaultTab="skills"
        mode="skills"
      />
    </>
  )
}
