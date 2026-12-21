'use client'

import { useId, useRef, useState } from 'react'
import { ChevronDownIcon } from 'lucide-react'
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

function Recipient({ name, target_id }: Pick<Review, 'name' | 'target_id'>) {
  const t = useTranslations('moldyHome.research')
  const id = useId()
  const [open, setOpen] = useState(false)
  const label = t('target', { name, id: target_id.slice(0, 8) })
  return (
    <div className="moldy-muted-panel">
      <Button
        type="button"
        variant="ghost"
        className="group h-auto min-h-11 w-full justify-between text-left whitespace-normal"
        aria-label={[label, t('fullTargetId')].join(' ')}
        aria-controls={id}
        aria-expanded={open}
        onClick={() => setOpen((visible) => !visible)}
      >
        <span className="min-w-0 wrap-anywhere">{label}</span>
        <span className="flex shrink-0 items-center gap-1 text-xs text-muted-foreground">
          {t('fullTargetId')}
          <ChevronDownIcon aria-hidden className="group-aria-expanded:rotate-180" />
        </span>
      </Button>
      <div id={id} hidden={!open} className="px-3 pb-3">
        <code className="text-xs break-all select-all">{target_id}</code>
      </div>
    </div>
  )
}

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
          <Recipient key={card.confirmation_id} name={card.name} target_id={card.target_id} />
          <p>{t(card.action === 'link' ? 'linkHelp' : 'shareHelp')}</p>
          {card.action === 'delegate' && (
            <blockquote className="max-h-48 overflow-y-auto whitespace-pre-wrap break-words border-l-2 pl-2">
              {card.instruction}
            </blockquote>
          )}
          <div className="flex flex-wrap gap-2">
            <Button
              className="h-auto min-h-11 max-w-full whitespace-normal"
              disabled={busy || (card.action === 'delegate' && !card.instruction)}
              onClick={() => void act(card.action === 'link' ? 'link' : 'delegate')}
            >
              {t(card.action)}
            </Button>
            <Button
              className="h-auto min-h-11 max-w-full whitespace-normal"
              variant="outline"
              disabled={busy}
              onClick={() => void act('reject')}
            >
              {t('reject')}
            </Button>
          </div>
        </>
      ) : (
        <Button
          className="h-auto min-h-11 max-w-full self-start whitespace-normal"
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
