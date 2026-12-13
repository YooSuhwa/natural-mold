'use client'

import { useRef, useState } from 'react'
import { useAuiState } from '@assistant-ui/react'
import { useTranslations } from 'next-intl'
import { z } from 'zod'
import { Button } from '@/components/ui/button'
import { useMoldyAgUiActivities } from '@/lib/ag-ui/activity-context'
import { findChatMessageLink } from '@/lib/ag-ui/chat-message-identity'
import {
  useApproveMemoryProposal,
  useRejectMemoryProposal,
  useMemoryProposal,
} from '@/lib/hooks/use-memory'
import { useAssistantThreadDynamicContext } from '../assistant-thread-context'

interface ProposalIdentity {
  id: string
  runId: string
  userId: string
  conversationId: string
  scope: 'user' | 'agent'
}

export function VerifiedMemoryChange({
  id,
  runId,
  userId,
  conversationId,
  scope,
}: ProposalIdentity) {
  const t = useTranslations('chat.memory')
  const query = useMemoryProposal(id)
  const approve = useApproveMemoryProposal()
  const reject = useRejectMemoryProposal()
  const sent = useRef(false)
  const [error, setError] = useState(false)
  const data = query.data
  if (query.isFetching || (!query.isFetchedAfterMount && !query.isError))
    return <p role="status">{t('running')}</p>
  if (
    query.isError ||
    !data ||
    data.id !== id ||
    data.user_id !== userId ||
    data.conversation_id !== conversationId ||
    (data.source_run_id && data.source_run_id !== runId) ||
    scope !== data.scope ||
    data.status === 'expired'
  )
    return <p>{t('missingProposal')}</p>
  if (data.status !== 'pending')
    return <p role="status">{t(data.status === 'approved' ? 'saved' : 'rejected')}</p>
  if (/<redacted>/i.test(data.content ?? ''))
    return (
      <p>
        {t('missingProposal')}{' '}
        <a href="/settings/memory" className="underline">
          {t('reviewInSettings')}
        </a>
      </p>
    )
  if (data.action !== 'create')
    return (
      <a href="/settings/memory" className="underline">
        {t('reviewInSettings')}
      </a>
    )
  const busy = approve.isPending || reject.isPending || approve.isSuccess || reject.isSuccess
  async function decide(allow: boolean) {
    if (busy || sent.current) return
    sent.current = true
    setError(false)
    try {
      if (allow) await approve.mutateAsync(id)
      else await reject.mutateAsync(id)
    } catch {
      setError(true)
      await query.refetch()
      sent.current = false
    }
  }
  return (
    <section className="space-y-2 rounded-lg border bg-card p-3 text-sm">
      <h3 className="font-medium">{t('proposed')}</h3>
      <p className="whitespace-pre-wrap wrap-anywhere">{data.content}</p>
      {data.reason && (
        <p className="text-xs text-muted-foreground">
          {t('reason')} · {data.reason}
        </p>
      )}
      {error && <p role="alert">{t('actionFailed')}</p>}
      <div className="flex flex-wrap justify-end gap-2">
        <Button variant="outline" size="sm" disabled={busy} onClick={() => void decide(false)}>
          {t('reject')}
        </Button>
        <Button size="sm" disabled={busy} onClick={() => void decide(true)}>
          {t('approve')}
        </Button>
      </div>
    </section>
  )
}

// Tool output is deliberately redacted. Resolve only journal pointers bound
// to this message, this run and this public call, through the owning user API.
export function MemoryReview({ toolCallId, running }: { toolCallId: string; running: boolean }) {
  const t = useTranslations('chat.memory')
  const { user, readOnlyConversation } = useAssistantThreadDynamicContext()
  const scope = useMoldyAgUiActivities()
  const message = useAuiState((s) => s.message)
  const link = scope && findChatMessageLink(message, scope.links)
  const runId = link?.physicalRunId
  const unavailable = (
    <p className="text-xs text-muted-foreground">{t(running ? 'running' : 'missingProposal')}</p>
  )
  if (!scope || !link || !runId || !user?.id || readOnlyConversation) return unavailable
  const matches = scope.activities.filter(
    (row) =>
      !row.subagentRunId &&
      row.physicalRunId === runId &&
      row.content.public_message_id === link.messageId &&
      row.content.public_tool_call_id === toolCallId &&
      row.activityType.startsWith('moldy.memory_'),
  )
  if (matches.length !== 1) return unavailable
  const { activityType, content } = matches[0]
  if (activityType === 'moldy.memory_saved') return <p>{t('savedDescription')}</p>
  if (activityType === 'moldy.memory_rejected') return <p>{t('rejectedDescription')}</p>
  const id = z.uuid().safeParse(content.proposal_id ?? content.id)
  if (
    activityType !== 'moldy.memory_proposed' ||
    !id.success ||
    (content.scope !== 'user' && content.scope !== 'agent')
  )
    return unavailable
  return (
    <VerifiedMemoryChange
      key={id.data}
      id={id.data}
      scope={content.scope}
      runId={runId}
      conversationId={scope.conversationId}
      userId={user.id}
    />
  )
}
