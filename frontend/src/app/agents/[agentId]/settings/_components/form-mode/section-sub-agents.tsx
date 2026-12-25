'use client'

import { useMemo, useState } from 'react'
import { useTranslations } from 'next-intl'
import { SettingsIcon, UsersIcon } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { useAgentAccess, withLinked } from '@/components/agent/agent-access-context'
import { Skeleton } from '@/components/ui/skeleton'
import { SubAgentsDialog } from '@/components/agent/sub-agents-dialog'
import { useAgents } from '@/lib/hooks/use-agents'

interface SectionSubAgentsProps {
  selectedSubAgentIds: Set<string>
  onToggleSubAgent: (id: string) => void
  currentAgentId: string
}

const MAX_VISIBLE_NAMES = 2

export function SectionSubAgents({
  selectedSubAgentIds,
  onToggleSubAgent,
  currentAgentId,
}: SectionSubAgentsProps) {
  const t = useTranslations('agent.settings.subAgents')
  const [open, setOpen] = useState(false)
  const { canEdit, links } = useAgentAccess()
  const { data: agents } = useAgents()

  const candidates = useMemo(
    () => agents?.filter((a) => a.id !== currentAgentId) ?? [],
    [agents, currentAgentId],
  )
  const selected = useMemo(
    () => withLinked(candidates, links.subAgents).filter((a) => selectedSubAgentIds.has(a.id)),
    [candidates, links.subAgents, selectedSubAgentIds],
  )

  const summary = useMemo(() => {
    if (!agents) return ''
    if (selected.length === 0) return t('placeholder')
    const visibleNames = selected.slice(0, MAX_VISIBLE_NAMES).map((a) => a.name)
    const more = selected.length - visibleNames.length
    return more > 0 ? `${visibleNames.join(', ')} +${more}` : visibleNames.join(', ')
  }, [agents, selected, t])

  if (!agents) {
    return <Skeleton className="h-11 w-full rounded-lg" />
  }

  return (
    <>
      <div className="flex items-center justify-between rounded-lg border px-4 py-3">
        <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
          <UsersIcon className="size-4 text-muted-foreground" />
          <span className="text-sm font-medium">{t('title')}</span>
          <span className="min-w-0 truncate text-sm text-muted-foreground">{summary}</span>
        </div>
        {canEdit ? (
          <Button
            variant="ghost"
            size="icon-sm"
            onClick={() => setOpen(true)}
            aria-label={t('manageTitle')}
          >
            <SettingsIcon className="size-4" />
          </Button>
        ) : null}
      </div>
      <SubAgentsDialog
        open={open}
        onOpenChange={setOpen}
        selectedSubAgentIds={selectedSubAgentIds}
        onToggleSubAgent={onToggleSubAgent}
        currentAgentId={currentAgentId}
      />
    </>
  )
}
