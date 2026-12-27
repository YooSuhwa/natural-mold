'use client'

import { absentTools, SkillToolRow } from '@/components/readiness/skill-tool-row'
import { useAgentReadiness } from '@/lib/hooks/use-readiness'

interface SkillToolNoticeProps {
  readonly agentId: string
  readonly selectedSkillIds: ReadonlySet<string>
  readonly selectedToolIds: ReadonlySet<string>
  readonly onToggleTool: (id: string) => void
  readonly selectedMcpToolIds: ReadonlySet<string>
  readonly onToggleMcpTool: (id: string) => void
}

export function SkillToolNotice({
  agentId,
  selectedSkillIds,
  selectedToolIds,
  onToggleTool,
  selectedMcpToolIds,
  onToggleMcpTool,
}: SkillToolNoticeProps) {
  const { data } = useAgentReadiness(agentId, selectedSkillIds.size > 0)
  const gaps = (data?.items ?? []).filter(
    (item) =>
      item.kind === 'skill_tool' &&
      item.agent_id === agentId &&
      !!item.id &&
      selectedSkillIds.has(item.id),
  )
  if (gaps.length === 0) return null
  return (
    <ul
      aria-live="polite"
      className="max-h-44 shrink-0 space-y-2 overflow-y-auto border-b border-border/60 p-3"
    >
      {gaps.map((item) => (
        <SkillToolRow
          key={`${item.id}:${absentTools(item).join()}`}
          item={item}
          agentId={agentId}
          added={item.candidates?.find(({ kind, id }) =>
            (kind === 'tool' ? selectedToolIds : selectedMcpToolIds).has(id),
          )}
          onConnect={({ kind, id }) => (kind === 'tool' ? onToggleTool : onToggleMcpTool)(id)}
        />
      ))}
    </ul>
  )
}
