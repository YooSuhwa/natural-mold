'use client'

import { useRef, useState } from 'react'
import { useTranslations } from 'next-intl'
import { Button } from '@/components/ui/button'
import type { MainContext } from '@/lib/ag-ui/moldy-agent-input'
import { apiFetch, ApiError } from '@/lib/api/client'
import { conversationGateFailureFromError } from '@/lib/chat-runs/conversation-gate-error'
import { currentOrgScope, isOrgScopeCurrent } from '@/lib/org-scope/org-scope-signal'

export type ResearchContext = {
  main: MainContext
  execution: string
  source: string
  refresh: () => Promise<unknown>
}
type Review = {
  target_id: string
  name: string
  action: 'link' | 'delegate' | 'next_turn' | 'rejected'
  confirmation_id: string
  instruction: string | null
}
type Operation = 'review' | 'link' | 'delegate' | 'reject'

export function Delegation({
  main,
  execution,
  source,
  target,
  refresh,
  proposalKey,
}: ResearchContext & { target: string; proposalKey?: string }) {
  const t = useTranslations('moldyHome.research')
  const failure = useTranslations('chat.page.recovery')
  const [card, setCard] = useState<Review>()
  const [error, setError] = useState<{ message: string; settings?: boolean }>()
  const [started, setStarted] = useState(false)
  const [busy, setBusy] = useState(false)
  const inFlight = useRef(false)
  const requests = useRef(new Map<Operation, string>())
  async function act(operation: Operation) {
    if (inFlight.current || started || (operation !== 'review' && !card)) return
    const scope = currentOrgScope()
    inFlight.current = true
    setBusy(true)
    setError(undefined)
    const request_id = proposalKey ?? requests.current.get(operation) ?? crypto.randomUUID()
    requests.current.set(operation, request_id)
    const base = { main, conversation_id: execution, request_id }
    const ref = { target_id: target, confirmation_id: card?.confirmation_id }
    try {
      if (operation === 'delegate') {
        await apiFetch('/api/moldy/work', {
          method: 'POST',
          signal: AbortSignal.timeout(30000),
          body: JSON.stringify({
            ...base,
            operation: 'task.start',
            typed_args: { instruction_ref: source, format: 'text', delegation: ref },
          }),
        })
        if (isOrgScopeCurrent(scope)) setStarted(true)
      } else {
        const result = await apiFetch<Review>('/api/moldy/delegations', {
          method: 'POST',
          signal: AbortSignal.timeout(30000),
          body: JSON.stringify({ ...base, operation, instruction_ref: source, ...ref }),
        })
        if (isOrgScopeCurrent(scope) && result.target_id === target) setCard(result)
      }
    } catch (cause) {
      if (!isOrgScopeCurrent(scope)) return
      const notice = conversationGateFailureFromError(cause)
      const denied = cause instanceof ApiError && [403, 404, 409, 422].includes(cause.status)
      if (denied || notice) {
        setCard(undefined)
        requests.current.clear()
      }
      const code = cause instanceof ApiError ? cause.code : undefined
      if (
        operation === 'review' &&
        cause instanceof ApiError &&
        cause.status === 409 &&
        (code === 'MOLDY_RESEARCH_RUNTIME' || code === 'MOLDY_RESEARCH_MEMORY')
      ) {
        setError({
          message: t(code === 'MOLDY_RESEARCH_RUNTIME' ? 'runtime' : 'memory'),
          settings: true,
        })
      } else if (code === 'ACCESS_READ_ONLY') {
        setError({ message: t('readOnly') })
      } else {
        setError({
          message: notice ? failure(notice.notice) : t(denied ? 'unavailable' : 'unknown'),
        })
      }
    } finally {
      if (isOrgScopeCurrent(scope)) {
        inFlight.current = false
        setBusy(false)
        if (operation !== 'review' || !card) void refresh()
      }
    }
  }
  if (started) return <p role="status">{t('started')}</p>
  if (card?.action === 'next_turn' || card?.action === 'rejected')
    return <p role="status">{t(card.action)}</p>
  return (
    <div className="flex min-w-0 flex-col gap-2 pb-3 text-sm">
      {error && <p role="alert">{error.message}</p>}
      {error?.settings && (
        <a
          className="inline-flex min-h-11 items-center self-start text-primary-strong-text underline"
          href={`/agents/${encodeURIComponent(target)}/settings`}
          target="_blank"
          rel="noopener noreferrer"
        >
          {t('settings')}
        </a>
      )}
      {card ? (
        <>
          <p className="break-all">{t('target', { name: card.name, id: card.target_id })}</p>
          <p>{t(card.action === 'link' ? 'linkHelp' : 'shareHelp')}</p>
          {card.action === 'delegate' && (
            <blockquote className="max-h-48 overflow-y-auto whitespace-pre-wrap break-words border-l-2 pl-2">
              {card.instruction}
            </blockquote>
          )}
          <div className="flex flex-wrap gap-2">
            <Button
              disabled={busy || (card.action === 'delegate' && !card.instruction)}
              onClick={() => void act(card.action === 'link' ? 'link' : 'delegate')}
            >
              {t(card.action)}
            </Button>
            <Button variant="outline" disabled={busy} onClick={() => void act('reject')}>
              {t('reject')}
            </Button>
          </div>
        </>
      ) : (
        <Button
          className="self-start"
          variant="outline"
          disabled={busy}
          onClick={() => void act('review')}
        >
          {t('review')}
        </Button>
      )}
    </div>
  )
}
