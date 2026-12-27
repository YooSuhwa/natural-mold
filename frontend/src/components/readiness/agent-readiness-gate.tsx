'use client'

import { useEffect, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { useTranslations } from 'next-intl'
import { PlugZapIcon } from 'lucide-react'

import { StatusChip } from '@/components/shared/status-chip'
import { Button } from '@/components/ui/button'
import { onAgentNotReady, signalMatches } from '@/lib/chat/agent-not-ready-signal'
import { useAgentReadiness } from '@/lib/hooks/use-readiness'
import { readinessQueryKeys } from '@/lib/query-keys/readiness'

import { onlySkillTools, pendingConnections } from './readiness-actions'
import { ReadinessDialog } from './readiness-dialog'
import { absenceOf, SkillToolFix, useAbsentToolNames } from './skill-tool-row'
import { useConnectSkillTool } from './use-connect-skill-tool'

export function AgentReadinessGate({
  agentId,
  agentName,
  conversationId,
}: {
  readonly agentId: string
  readonly agentName?: string | null
  readonly conversationId?: string | null
}) {
  const t = useTranslations('readiness.panel')
  const qc = useQueryClient()
  const { data } = useAgentReadiness(agentId)
  const [open, setOpen] = useState(false)
  const skillTool = useConnectSkillTool(agentId)
  const absent = useAbsentToolNames()

  useEffect(
    () =>
      onAgentNotReady((signal) => {
        if (!signalMatches(signal, agentId, conversationId)) return
        void qc.invalidateQueries({ queryKey: readinessQueryKeys.detail(agentId) })
        setOpen(true)
      }),
    [agentId, conversationId, qc],
  )

  const hasSearch = data?.items.some((item) => item.search_accounts)
  const notReady = data && data.overall !== 'ready'
  const gaps = data ? onlySkillTools(data.items) : []
  const gap = gaps.length === 1 && gaps[0].name ? gaps[0] : null
  return (
    <>
      {notReady ? (
        <div className="flex flex-wrap items-center gap-2 border-b border-border/60 px-4 py-2 text-sm">
          <PlugZapIcon className="size-4 text-muted-foreground" aria-hidden />
          <span className="min-w-0 flex-1">
            {gap
              ? t(`collapsed.${absenceOf(gap)}`, { name: gap.name ?? '', tools: absent(gap) })
              : t(gaps.length > 0 ? 'collapsed.skill_tools' : `collapsed.${data.overall}`, {
                  count: pendingConnections(data.items),
                })}
          </span>
          {gap ? (
            <SkillToolFix
              item={gap}
              agentId={agentId}
              pending={skillTool.pending}
              onConnect={(tool) => void skillTool.connect(tool)}
            />
          ) : null}
          <StatusChip variant={data.overall} />
          <Button size="sm" variant="outline" onClick={() => setOpen(true)}>
            {t('open')}
          </Button>
        </div>
      ) : hasSearch ? (
        <div className="flex justify-end px-4 py-1">
          <Button size="sm" variant="ghost" onClick={() => setOpen(true)}>
            <PlugZapIcon aria-hidden />
            {t('search.title')}
          </Button>
        </div>
      ) : null}
      <ReadinessDialog open={open} onOpenChange={setOpen} agentId={agentId} agentName={agentName} />
    </>
  )
}
