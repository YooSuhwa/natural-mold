'use client'

import { useState } from 'react'
import { Handle, Position } from '@xyflow/react'
import { PlusIcon, TrashIcon } from 'lucide-react'
import { useTranslations } from 'next-intl'

import { useAgentAccess, withLinked } from '@/components/agent/agent-access-context'
import { IconButton } from '@/components/shared/icon-button'
import { Button } from '@/components/ui/button'
import { ToolsSkillsDialog } from '../dialogs/tools-skills-dialog'
import { useAllMcpTools } from '@/lib/hooks/use-mcp-servers'
import type { Skill } from '@/lib/types/skill'
import type { Tool } from '@/lib/types'

export interface ToolboxNodeData {
  allTools: Tool[]
  selectedToolIds: Set<string>
  onToggleTool: (toolId: string) => void
  selectedMcpToolIds?: Set<string>
  onToggleMcpTool?: (toolId: string) => void
  allSkills?: Skill[]
  selectedSkillIds?: Set<string>
  onToggleSkill?: (skillId: string) => void
  [key: string]: unknown
}

export function ToolboxNode({ data }: { data: ToolboxNodeData }) {
  const t = useTranslations('agent.visualSettings')
  const mcp = useTranslations('mcp.detail')
  const { links } = useAgentAccess()
  const [dialogOpen, setDialogOpen] = useState(false)

  const {
    allTools = [],
    selectedToolIds,
    onToggleTool,
    selectedMcpToolIds = new Set<string>(),
    onToggleMcpTool = () => {},
    allSkills = [],
    selectedSkillIds = new Set<string>(),
    onToggleSkill = () => {},
  } = data
  const toolIds = selectedToolIds instanceof Set ? selectedToolIds : new Set<string>()
  const mcpIds = selectedMcpToolIds instanceof Set ? selectedMcpToolIds : new Set<string>()
  const skillIds = selectedSkillIds instanceof Set ? selectedSkillIds : new Set<string>()

  const selectedTools = allTools.filter((tool) => toolIds.has(tool.id))
  const { data: allMcpTools } = useAllMcpTools()
  const selectedMcpTools = withLinked(allMcpTools ?? [], links.mcpTools).filter((mt) =>
    mcpIds.has(mt.id),
  )

  return (
    <>
      <Handle
        type="target"
        position={Position.Left}
        className="moldy-flow-handle moldy-flow-handle-toolbox"
      />
      <div className="moldy-flow-node nowheel w-56">
        <div className="flex items-center justify-between border-b px-3 py-2">
          <span className="text-xs font-semibold uppercase tracking-wider text-muted-foreground">
            {t('nodes.toolbox')}
          </span>
          <Button
            variant="ghost"
            size="icon-xs"
            aria-label={t('addToolsDialog.title')}
            onClick={() => setDialogOpen(true)}
          >
            <PlusIcon className="size-3" />
          </Button>
        </div>

        <div className="px-1 py-1">
          {selectedTools.length === 0 && selectedMcpTools.length === 0 ? (
            <p className="px-2 py-2 text-xs text-muted-foreground">{t('toolbox.empty')}</p>
          ) : (
            <div className="max-h-40 overflow-y-auto">
              {selectedTools.map((tool) => (
                <div
                  key={tool.id}
                  className="group flex items-center justify-between rounded-md px-2 py-1 hover:bg-muted/50"
                >
                  <span className="truncate text-xs">{tool.name}</span>
                  <IconButton
                    size="icon-sm"
                    onClick={() => onToggleTool(tool.id)}
                    className="shrink-0 text-muted-foreground hover:text-destructive pointer-coarse:size-11"
                    label={t('toolbox.remove') + ' · ' + tool.name}
                  >
                    <TrashIcon className="size-3" />
                  </IconButton>
                </div>
              ))}
              {selectedMcpTools.map((tool) => (
                <div
                  key={tool.id}
                  className="group flex items-center justify-between rounded-md px-2 py-1 hover:bg-muted/50"
                  title={[tool.server_name, 'MCP'].filter(Boolean).join(' · ')}
                >
                  <span className="truncate text-xs">
                    {tool.name}
                    <span className="ml-1 text-xs text-muted-foreground/70">
                      {'unsupported_stdio' in tool && tool.unsupported_stdio
                        ? mcp('unsupportedStdio')
                        : t('toolbox.mcp')}
                    </span>
                  </span>
                  <IconButton
                    size="icon-sm"
                    onClick={() => onToggleMcpTool(tool.id)}
                    className="shrink-0 text-muted-foreground hover:text-destructive pointer-coarse:size-11"
                    label={[t('toolbox.remove'), tool.server_name, tool.name]
                      .filter(Boolean)
                      .join(' · ')}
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
        allTools={allTools}
        selectedToolIds={toolIds}
        onToggleTool={onToggleTool}
        selectedMcpToolIds={mcpIds}
        onToggleMcpTool={onToggleMcpTool}
        allSkills={allSkills}
        selectedSkillIds={skillIds}
        onToggleSkill={onToggleSkill}
        defaultTab="tools"
        mode="tools"
      />
    </>
  )
}
