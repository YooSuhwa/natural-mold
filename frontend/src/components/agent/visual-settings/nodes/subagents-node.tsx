'use client'

import { useState } from 'react'
import { Handle, Position } from '@xyflow/react'
import { PlusIcon, TrashIcon } from 'lucide-react'
import { useTranslations } from 'next-intl'
import { IconButton } from '@/components/shared/icon-button'
import { Button } from '@/components/ui/button'
import { SubAgentsDialog } from '@/components/agent/sub-agents-dialog'
import { useAgents } from '@/lib/hooks/use-agents'

export interface SubagentsNodeData {
  selectedSubAgentIds: Set<string>
  onToggleSubAgent: (id: string) => void
  currentAgentId: string
  [key: string]: unknown
}

export function SubagentsNode({ data }: { data: SubagentsNodeData }) {
  const t = useTranslations('agent.visualSettings')
  const [dialogOpen, setDialogOpen] = useState(false)
  const { data: agents } = useAgents()

  const { selectedSubAgentIds, onToggleSubAgent, currentAgentId = '' } = data
  const ids = selectedSubAgentIds instanceof Set ? selectedSubAgentIds : new Set<string>()
  const selected = (agents ?? []).filter((a) => ids.has(a.id))

  return (
    <>
      <Handle
        type="target"
        position={Position.Left}
        className="moldy-flow-handle moldy-flow-handle-subagents"
      />
      <div className="moldy-flow-node nowheel w-56">
        <div className="flex items-center justify-between border-b px-3 py-2">
          <span className="text-xs font-semibold uppercase tracking-wider text-muted-foreground">
            {t('nodes.subagents')}
          </span>
          <Button
            variant="ghost"
            size="icon-xs"
            aria-label={t('subagents.add')}
            onClick={() => setDialogOpen(true)}
          >
            <PlusIcon className="size-3" />
          </Button>
        </div>

        <div className="px-1 py-1">
          {selected.length === 0 ? (
            <p className="px-2 py-2 text-xs text-muted-foreground">{t('subagents.empty')}</p>
          ) : (
            <div className="max-h-40 overflow-y-auto">
              {selected.map((agent) => (
                <div
                  key={agent.id}
                  className="group flex items-center justify-between rounded-md px-2 py-1 hover:bg-muted/50"
                >
                  <span className="truncate text-xs">{agent.name}</span>
                  <IconButton
                    size="icon-sm"
                    onClick={() => onToggleSubAgent(agent.id)}
                    className="shrink-0 text-muted-foreground hover:text-destructive pointer-coarse:size-11"
                    label={t('subagents.remove') + ' · ' + agent.name}
                  >
                    <TrashIcon className="size-3" />
                  </IconButton>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>

      <SubAgentsDialog
        open={dialogOpen}
        onOpenChange={setDialogOpen}
        selectedSubAgentIds={ids}
        onToggleSubAgent={onToggleSubAgent}
        currentAgentId={currentAgentId}
      />
    </>
  )
}
