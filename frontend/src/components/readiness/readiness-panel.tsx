'use client'

import { useState } from 'react'
import { useTranslations } from 'next-intl'
import { toast } from 'sonner'

import { RequestAccessDialog } from '@/components/access-requests/request-access-dialog'
import { useNotifyOwner } from '@/lib/hooks/use-readiness'
import type { AgentReadiness } from '@/lib/types/readiness'

import { CredentialBindingDialog } from './credential-binding-dialog'
import {
  onlySkillTools,
  pendingConnections,
  readinessItemAction,
  type ReadinessItemAction,
} from './readiness-actions'
import { ReadinessItemRow } from './readiness-item-row'
import { absentTools, SkillToolRow } from './skill-tool-row'
import { useConnectSkillTool } from './use-connect-skill-tool'

type BindAction = Extract<ReadinessItemAction, { type: 'bind' }>
type RequestAction = Extract<ReadinessItemAction, { type: 'request' }>

interface ReadinessPanelProps {
  readonly agentId: string
  readonly agentName?: string | null
  readonly readiness: AgentReadiness
  readonly canContinue?: () => boolean
  readonly onConnected?: () => void
}

export function ReadinessPanel({
  agentId,
  agentName,
  readiness,
  canContinue,
  onConnected,
}: ReadinessPanelProps) {
  const t = useTranslations('readiness.panel')
  const notify = useNotifyOwner(agentId)
  const skillTool = useConnectSkillTool(agentId)
  const [binding, setBinding] = useState<BindAction | null>(null)
  const [request, setRequest] = useState<RequestAction | null>(null)

  const run = (action: ReadinessItemAction) => {
    if (canContinue?.() === false) return
    if (action.type === 'bind') setBinding(action)
    else if (action.type === 'request') setRequest(action)
    else if (action.type === 'notify') {
      notify.mutate(undefined, {
        onSuccess: ({ notified }) =>
          notified > 0 ? toast.success(t('notifySent')) : toast.error(t('notifyNone')),
        onError: () => toast.error(t('notifyFailed')),
      })
    }
  }

  return (
    <div className="space-y-3">
      <p className="text-sm text-muted-foreground" aria-live="polite">
        {readiness.overall === 'ready' && readiness.items.some((item) => item.search_accounts)
          ? t('search.hint')
          : t(
              onlySkillTools(readiness.items).length > 0
                ? 'summary.skill_tool'
                : `summary.${readiness.overall}`,
              { count: pendingConnections(readiness.items) },
            )}
      </p>
      <ul className="space-y-2">
        {readiness.items.map((item, index) => {
          const key = `${item.agent_id ?? index}:${item.kind}:${item.id ?? `count-${index}`}:${item.result}:${absentTools(item).join()}`
          return item.kind === 'skill_tool' ? (
            <SkillToolRow
              key={key}
              item={item}
              agentId={agentId}
              pending={skillTool.pending}
              onConnect={(tool) => {
                if (canContinue?.() !== false) void skillTool.connect(tool)
              }}
            />
          ) : (
            <ReadinessItemRow
              key={key}
              item={item}
              action={readinessItemAction(item, agentId)}
              notified={(notify.data?.notified ?? 0) > 0}
              notifying={notify.isPending}
              onAction={run}
            />
          )
        })}
      </ul>
      {binding ? (
        <CredentialBindingDialog
          open
          onOpenChange={(open) => !open && setBinding(null)}
          target={binding}
          agentName={agentName}
          canContinue={canContinue}
          onConnected={onConnected}
        />
      ) : null}
      {request ? (
        <RequestAccessDialog
          open
          onOpenChange={(open) => !open && setRequest(null)}
          resourceType={request.resourceType}
          resourceId={request.resourceId}
          resourceName={request.resourceName}
        />
      ) : null}
    </div>
  )
}
