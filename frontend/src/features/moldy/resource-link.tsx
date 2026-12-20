'use client'

import { useRef, useState } from 'react'
import { toast } from 'sonner'
import { useTranslations, useFormatter } from 'next-intl'
import { Button } from '@/components/ui/button'
import type { MainContext } from '@/lib/ag-ui/moldy-agent-input'
import { apiFetch, ApiError } from '@/lib/api/client'
import { conversationGateFailureFromError } from '@/lib/chat-runs/conversation-gate-error'
import { currentOrgScope, isOrgScopeCurrent } from '@/lib/org-scope/org-scope-signal'

type Operation = 'review' | 'confirm' | 'reject'
export type CreatedAgent = { workId: string; agentId: string }
export type LinkTarget = { id: string; revision: string }
export type SkillPair = {
  recipient: LinkTarget
  skill: LinkTarget
  agent_name: string
  skill_name: string
}
type ResourceDecision = {
  agent_id?: string | null
  agent_name?: string | null
  confirmation_id: string
  name: string
  source: string | null
  version: string
  state: 'connect' | 'disconnect' | 'connected' | 'disconnected' | 'rejected'
}
type Props = {
  created?: CreatedAgent
  recipient?: LinkTarget
  main: MainContext
  conversation: string
  kind: 'mcp_tool' | 'skill'
  target: string
  revision: string
  refresh?: () => void
}

export function ResourceLink({
  main,
  conversation,
  kind,
  target,
  revision,
  refresh,
  created,
  recipient,
}: Props) {
  const t = useTranslations('moldyHome.resourceLink')
  const format = useFormatter()
  const failure = useTranslations('chat.page.recovery')
  const [card, setCard] = useState<ResourceDecision>()
  const [error, setError] = useState<string>()
  const [retry, setRetry] = useState<Operation>()
  const [busy, setBusy] = useState(false)
  const pending = useRef(false)
  const id = useRef<string | undefined>(undefined)
  async function submit(operation: Operation) {
    if (pending.current || (operation !== 'review' && !card)) return
    pending.current = true
    setBusy(true)
    setError(undefined)
    const scope = currentOrgScope()
    id.current ??= crypto.randomUUID()
    try {
      const next = await apiFetch<ResourceDecision>('/api/moldy/links', {
        method: 'POST',
        signal: AbortSignal.timeout(30000),
        body: JSON.stringify({
          main,
          conversation_id: conversation,
          operation,
          target_id: target,
          build_work_id: created?.workId,
          recipient,
          kind,
          revision,
          request_id: id.current,
          confirmation_id: operation === 'review' ? undefined : card?.confirmation_id,
        }),
      })
      if (!isOrgScopeCurrent(scope)) return
      id.current = undefined
      setRetry(undefined)
      if (
        (next.agent_id ?? undefined) !== (recipient?.id ?? created?.agentId) ||
        ((recipient || created) && !next.agent_name) ||
        (recipient &&
          (next.version !== revision ||
            (card && operation !== 'review' && next.confirmation_id !== card.confirmation_id)))
      ) {
        setCard(undefined)
        setError(t('changed'))
        return
      }
      setCard(next)
      if (operation === 'confirm') {
        if (recipient && (next.state === 'connected' || next.state === 'disconnected'))
          toast.success(t(next.state))
        refresh?.()
      }
    } catch (cause) {
      if (!isOrgScopeCurrent(scope)) return
      const notice = conversationGateFailureFromError(cause)
      if (notice || (cause instanceof ApiError && [403, 404, 409, 422].includes(cause.status))) {
        id.current = undefined
        setCard(undefined)
        setRetry(undefined)
        setError(notice ? failure(notice.notice) : t('changed'))
        refresh?.()
      } else {
        setError(t('unknown'))
        setRetry(operation)
      }
    } finally {
      pending.current = false
      if (isOrgScopeCurrent(scope)) setBusy(false)
    }
  }
  function version(value: string) {
    if (!/^\d{4}-\d{2}-\d{2}T/.test(value)) return value
    const stamp = new Date(/(?:Z|[+-]\d\d:\d\d)$/.test(value) ? value : value + 'Z')
    return Number.isFinite(stamp.getTime())
      ? format.dateTime(stamp, { dateStyle: 'medium', timeStyle: 'medium' })
      : value
  }
  const ready = card?.state === 'connect' || card?.state === 'disconnect'
  return (
    <div className="grid min-w-0 gap-2 pb-3 text-sm">
      {error && <p role="alert">{error}</p>}
      {retry ? (
        <Button onClick={() => void submit(retry)} disabled={busy} variant="outline">
          {t('retry')}
        </Button>
      ) : card && ready ? (
        <>
          <p className="break-all">
            {t('target', { name: card.name, version: version(card.version) })}
            {recipient && ' · ' + target.slice(0, 8)}
          </p>
          {card.source && <p className="break-all text-muted-foreground">{card.source}</p>}
          {recipient && (
            <p className="break-all">
              {t('target', { name: card.agent_name ?? '', version: version(recipient.revision) })}
            </p>
          )}
          {recipient ? (
            <p className="break-all">
              {t(card.state === 'connect' ? 'recipientHelp' : 'recipientRemove', {
                name: card.agent_name ?? '',
                id: recipient.id.slice(0, 8),
                skill: card.name,
              })}
            </p>
          ) : created ? (
            <p className="break-all">
              {t(card.state === 'connect' ? 'createdHelp' : 'createdRemove', {
                name: card.agent_name ?? '',
              })}
            </p>
          ) : (
            <p>{card.state === 'connect' ? t('confirmHelp') : t('disconnectHelp')}</p>
          )}
          <div className="flex flex-wrap gap-2">
            <Button disabled={busy} onClick={() => void submit('confirm')}>
              {t(
                recipient && card.state === 'connect'
                  ? 'connectRecipient'
                  : created && card.state === 'connect'
                    ? 'connectCreated'
                    : card.state,
              )}
            </Button>
            <Button disabled={busy} variant="outline" onClick={() => void submit('reject')}>
              {t('reject')}
            </Button>
          </div>
        </>
      ) : (
        <>
          {card && <p role="status">{t(card.state)}</p>}
          <Button disabled={busy} variant="outline" onClick={() => void submit('review')}>
            {t('review')}
          </Button>
        </>
      )}
    </div>
  )
}
