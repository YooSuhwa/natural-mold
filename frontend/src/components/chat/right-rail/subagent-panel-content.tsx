'use client'

import { useTranslations } from 'next-intl'
import { useAtomValue } from 'jotai'
import { useSharedSubagentRuntime } from '@/lib/chat/langgraph-runtime/subagent-runtime'
import type { SubagentPayload } from '@/lib/stores/chat-right-rail'
import { chatSubagentNamesAtom, resolveSubagentDisplayName } from '@/lib/stores/chat-subagent-names'

import { useChildTasks } from '@/lib/hooks/use-child-tasks'
import { AgUiSubagentDetails, childDisplayStatus } from '../ag-ui-subagent-details'
import { ManagedChildTask } from './managed-child-task'

interface Props {
  payload: SubagentPayload
}

export function SubagentPanelContent({ payload }: Props) {
  if (payload.conversationId && payload.childTaskId) {
    return <ManagedChildTask conversationId={payload.conversationId} taskId={payload.childTaskId} />
  }
  return payload.conversationId ? (
    <LegacyChildPanel conversationId={payload.conversationId} payload={payload} />
  ) : (
    <StreamSubagentPanel payload={payload} />
  )
}

function LegacyChildPanel({ conversationId, payload }: Props & { conversationId: string }) {
  const t = useTranslations('chat.childTasks')
  const list = useChildTasks(conversationId)
  if (list.isPending) return <p role="status">{t('loading')}</p>
  if (!list.allowLegacyDetails) return <p role="status">{t('unavailable')}</p>
  return <StreamSubagentPanel payload={payload} />
}

function StreamSubagentPanel({ payload }: Props) {
  const t = useTranslations('chat.rightRail')
  const runtime = useSharedSubagentRuntime(payload.conversationId)
  const selected = payload.subagentRunId
    ? runtime?.subagentsByRunId.get(payload.subagentRunId)
    : null
  const subagent = selected?.id === payload.toolCallId ? selected : null
  const subagentNames = useAtomValue(chatSubagentNamesAtom)
  const fallback = useTranslations('chat.toolUi.subAgent')('fallbackName')
  const tChildren = useTranslations('chat.childTasks')
  if ((payload.subagentRunId || runtime) && (!payload.conversationId || !subagent)) {
    return <p role="status">{tChildren('unavailable')}</p>
  }
  const agentName = resolveSubagentDisplayName(
    payload.conversationId ? subagentNames[payload.conversationId] : undefined,
    subagent?.name ?? payload.agentName,
    subagent ? fallback : undefined,
  )
  const input = subagent?.taskInput ?? payload.input
  const hasInput = Boolean(input && input.trim().length > 0)

  return (
    <div className="space-y-4">
      <section>
        <h3 className="mb-2 text-xs font-semibold uppercase tracking-wider text-muted-foreground">
          {t('agent')}
        </h3>
        <p className="text-sm font-medium text-foreground">{agentName}</p>
        {subagent ? (
          <p className="mt-1 text-xs text-muted-foreground">
            {tChildren(`status.${childDisplayStatus(subagent)}`)}
          </p>
        ) : null}
      </section>

      {hasInput ? (
        <section>
          <h3 className="mb-2 text-xs font-semibold uppercase tracking-wider text-muted-foreground">
            {t('input')}
          </h3>
          <pre className="whitespace-pre-wrap break-words rounded-md border border-border/60 bg-card p-3 text-xs leading-relaxed text-foreground/90">
            {input}
          </pre>
        </section>
      ) : null}

      <section>
        <h3 className="mb-2 text-xs font-semibold uppercase tracking-wider text-muted-foreground">
          {t('output')}
        </h3>
        {subagent ? (
          <AgUiSubagentDetails child={subagent} />
        ) : (
          <p className="rounded-md border border-dashed border-border/60 bg-muted/40 p-3 text-xs text-muted-foreground">
            {t('subagentPending')}
          </p>
        )}
      </section>
    </div>
  )
}
