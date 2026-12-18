'use client'

import { conversationQueryKeys } from '@/lib/query-keys/conversations'
import { useRef, useState } from 'react'
import { useRouter } from 'next/navigation'
import { useQuery } from '@tanstack/react-query'
import { useFormatter, useTranslations } from 'next-intl'
import { Button } from '@/components/ui/button'
import { DialogShell } from '@/components/shared/dialog-shell'
import { Skeleton } from '@/components/ui/skeleton'
import { apiFetch } from '@/lib/api/client'
import type { TriggerRun } from '@/lib/types'
import { currentOrgScope, isOrgScopeCurrent } from '@/lib/org-scope/org-scope-signal'
import { redactSensitiveText } from '@/lib/chat/sensitive-display'
import { useChatConversationId } from './conversation-context'

interface Origin {
  source: string
  message_id: string | null
  title: string | null
  sender: string | null
  recipient: string | null
  conversation_id: string | null
  agent_id: string | null
  trigger_id: string | null
  run_id: string | null
}

function Firing({ origin, owner }: { origin: Origin; owner: string }) {
  const [open, setOpen] = useState(false)
  const button = useRef<HTMLButtonElement>(null)
  const t = useTranslations('chat.inboxMessage')
  const format = useFormatter()
  const scope = currentOrgScope()
  const run = useQuery({
    queryKey: conversationQueryKeys.firing(
      origin.trigger_id,
      origin.run_id,
      owner,
      scope.generation,
    ),
    enabled: open,
    retry: false,
    gcTime: 0,
    queryFn: () => apiFetch<TriggerRun>(`/api/triggers/${origin.trigger_id}/runs/${origin.run_id}`),
  })
  const valid =
    run.isSuccess && !run.isFetching && run.data.id === origin.run_id && isOrgScopeCurrent(scope)
  return (
    <>
      <Button
        ref={button}
        variant="link"
        size="sm"
        className="h-auto max-w-full whitespace-normal break-all p-0 text-xs"
        onClick={() => setOpen(true)}
      >
        {redactSensitiveText(origin.title ?? '')}
      </Button>
      <DialogShell
        open={open}
        height="auto"
        onOpenChange={(next) => {
          setOpen(next)
          if (!next) requestAnimationFrame(() => button.current?.focus())
        }}
      >
        <DialogShell.Header
          title={t('runTitle')}
          description={redactSensitiveText(origin.title ?? '')}
        />
        <DialogShell.Body>
          {run.isFetching ? (
            <Skeleton className="h-12 w-full" />
          ) : valid && run.data ? (
            <div className="min-w-0 space-y-3 text-sm">
              <p className="flex flex-wrap gap-2 text-muted-foreground">
                <span>{run.data.source === 'run_now' ? t('manual') : t('scheduled')}</span>
                <time dateTime={run.data.started_at}>
                  {format.dateTime(
                    new Date(
                      /(Z|[+-]\d\d:\d\d)$/.test(run.data.started_at)
                        ? run.data.started_at
                        : run.data.started_at + 'Z',
                    ),
                    { dateStyle: 'medium', timeStyle: 'medium', timeZone: 'Asia/Seoul' },
                  )}
                </time>
              </p>
              <p role="status">
                {run.data.status === 'success'
                  ? t('status.success')
                  : run.data.status === 'running'
                    ? t('running')
                    : run.data.status === 'failed'
                      ? t('status.error')
                      : t('ended')}
              </p>
            </div>
          ) : (
            <p role="alert">{t('unavailable')}</p>
          )}
        </DialogShell.Body>
      </DialogShell>
    </>
  )
}

function VerifiedOrigin({
  id,
  owner,
  ids,
}: {
  id: string
  owner: string
  ids: (string | undefined)[]
}) {
  const scope = currentOrgScope()
  const t = useTranslations('chat.inboxMessage')
  const router = useRouter()
  const query = useQuery({
    queryKey: conversationQueryKeys.origins(id, owner, scope.generation),
    gcTime: 0,
    retry: false,
    refetchOnMount: 'always',
    refetchOnWindowFocus: 'always',
    queryFn: ({ signal }) =>
      apiFetch<Record<string, Origin>>(`/api/conversations/${id}/message-origins`, { signal }),
  })
  if (
    !query.isFetchedAfterMount ||
    query.isFetching ||
    !query.isSuccess ||
    !isOrgScopeCurrent(scope)
  )
    return null
  const key = ids.find((key) => key && Object.hasOwn(query.data, key))
  if (!key) return null
  const origin = query.data[key]
  const visit = async () => {
    const refreshed = await query.refetch()
    const latest = refreshed.isSuccess ? refreshed.data[key] : undefined
    if (
      !latest?.agent_id ||
      !latest.conversation_id ||
      !isOrgScopeCurrent(scope) ||
      latest.agent_id !== origin.agent_id ||
      latest.conversation_id !== origin.conversation_id ||
      latest.message_id !== origin.message_id ||
      latest.source !== origin.source
    )
      return
    const hash = latest.message_id ? '#message=' + encodeURIComponent(latest.message_id) : ''
    router.push(`/agents/${latest.agent_id}/conversations/${latest.conversation_id}${hash}`)
  }
  const schedule = origin.source === 'scheduled' || origin.source === 'run_now'
  const label = schedule
    ? origin.source === 'scheduled'
      ? t('scheduled')
      : t('manual')
    : origin.sender && origin.recipient
      ? redactSensitiveText(`${origin.sender} → ${origin.recipient}`)
      : t('agentInput')
  return (
    <div
      data-moldy-origin={origin.source}
      className="mb-1 flex max-w-full flex-wrap items-center gap-1 break-all text-xs text-muted-foreground"
    >
      <span>{label}</span>
      {origin.title && schedule && origin.trigger_id && origin.run_id && (
        <Firing origin={origin} owner={owner} />
      )}
      {origin.title && origin.agent_id && origin.conversation_id && (
        <Button
          variant="link"
          size="sm"
          className="h-auto min-w-0 max-w-full whitespace-normal break-all p-0 text-xs"
          onClick={visit}
        >
          {t('origin', { title: redactSensitiveText(origin.title) })}
        </Button>
      )}
    </div>
  )
}

export function MessageOrigin({ owner, ids }: { owner?: string; ids: (string | undefined)[] }) {
  const id = useChatConversationId()
  return id && owner && ids.some(Boolean) ? (
    <VerifiedOrigin key={id} id={id} owner={owner} ids={ids} />
  ) : null
}
