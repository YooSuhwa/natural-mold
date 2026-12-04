'use client'

import { useState } from 'react'
import Link from 'next/link'
import { useFormatter, useNow, useTranslations } from 'next-intl'
import { toast } from 'sonner'

import { SettingsSectionCard } from '@/components/shared/settings-section-card'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import { Textarea } from '@/components/ui/textarea'
import { AskAnswerForm } from '@/features/workflows/components/ask-answer-form'
import { ApiError } from '@/lib/api/client'
import { useDecideApproval } from '@/lib/hooks/use-approvals'
import type {
  ApprovalAction,
  ApprovalDecisionType,
  ApprovalView,
  InboxDecision,
} from '@/lib/types/approval'

function argsText(value: unknown): string {
  try {
    return JSON.stringify(value ?? {}, null, 2)
  } catch {
    return String(value)
  }
}

function approvalHref(request: ApprovalView, conversationLink?: string | null): string | null {
  if (request.source === 'room') {
    if (!request.room_id || !request.assignment_id || conversationLink === null) return null
    return `/projects/${encodeURIComponent(request.room_id)}?assignment=${encodeURIComponent(request.assignment_id)}`
  }
  if (conversationLink !== undefined) return conversationLink
  if (!request.conversation_id) return null
  return request.agent_id
    ? `/agents/${request.agent_id}/conversations/${request.conversation_id}`
    : '/'
}

const DECISION_ORDER: readonly ApprovalDecisionType[] = ['approve', 'edit', 'reject']

/**
 * One tool approval request with its decision controls: the approval inbox card, also shown
 * where the request belongs (a conversation's background tasks). Decided once on the server,
 * wherever it is decided.
 */
export function ApprovalRequestCard({
  request,
  title,
  conversationLink,
  checkingAccess = false,
  onDecided,
}: {
  request: ApprovalView
  /** Heading instead of the agent's name. */
  title?: string
  /** Optional personal conversation link. Pass `null` to hide either kind of link. */
  conversationLink?: string | null
  checkingAccess?: boolean
  /** Called after the decision was accepted. */
  onDecided?: () => void
}) {
  const t = useTranslations('approvals')
  const format = useFormatter()
  const now = useNow({ updateInterval: 60_000 })
  const decide = useDecideApproval()
  const pending = request.status === 'pending'
  const room = request.source === 'room'
  const onlyAction = request.actions.length === 1 ? request.actions[0] : undefined
  const projectedTool =
    room &&
    pending &&
    request.kind === 'tool' &&
    request.room_id &&
    request.assignment_id &&
    new Date(request.expires_at) > now &&
    onlyAction &&
    onlyAction.args === null &&
    onlyAction.description === null &&
    onlyAction.allowed_decisions.length === 2 &&
    onlyAction.allowed_decisions.includes('approve') &&
    onlyAction.allowed_decisions.includes('reject')
      ? onlyAction.name
      : null
  const toolLabel =
    projectedTool === 'current_datetime'
      ? t('roomClockAction')
      : projectedTool === 'naver_search_news'
        ? t('roomNewsAction')
        : null
  const actions: ApprovalAction[] = room
    ? request.actions.map((action, index) => ({
        name: toolLabel ?? t('roomAction', { number: index + 1 }),
        description: null,
        args: null,
        allowed_decisions: action.allowed_decisions.filter(
          (d) => d === 'approve' || d === 'reject',
        ),
      }))
    : request.actions
  const [choices, setChoices] = useState<ApprovalDecisionType[]>(() =>
    actions.map((action) => (action.allowed_decisions.includes('approve') ? 'approve' : 'reject')),
  )
  const [edits, setEdits] = useState<string[]>(() => actions.map((a) => argsText(a.args)))
  if (checkingAccess) return <Skeleton className="h-24 w-full" />
  const href = approvalHref(request, conversationLink)

  const submit = (decisions: InboxDecision[]) =>
    decide.mutate(
      { id: request.id, decisions },
      {
        onSuccess: () => {
          toast.success(t(room ? 'toast.roomDecided' : 'toast.decided'))
          onDecided?.()
        },
        onError: (error) => {
          const code = error instanceof ApiError ? error.code : ''
          const known = ['approval_stale', 'approval_expired', 'agent_emergency_stopped']
          toast.error(t(known.includes(code) ? `errors.${code}` : 'errors.generic'))
        },
      },
    )

  const built = (): InboxDecision[] | null => {
    const decisions: InboxDecision[] = []
    for (const [index, choice] of choices.entries()) {
      if (choice !== 'edit') {
        decisions.push({ type: choice })
        continue
      }
      try {
        const parsed: unknown = JSON.parse(edits[index] ?? '{}')
        if (parsed === null || typeof parsed !== 'object' || Array.isArray(parsed)) return null
        decisions.push({ type: 'edit', edited_action: { args: parsed as Record<string, unknown> } })
      } catch {
        return null
      }
    }
    return decisions
  }

  return (
    <SettingsSectionCard
      title={title ?? (request.agent_name || t(room ? 'roomRequest' : 'unknownAgent'))}
    >
      <div className="mb-3 flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
        <Badge variant="outline">{t(`source.${request.source}`)}</Badge>
        <Badge variant={pending ? 'secondary' : 'outline'}>{t(`status.${request.status}`)}</Badge>
        {pending ? (
          <span>
            {t('expires', { when: format.relativeTime(new Date(request.expires_at), now) })}
          </span>
        ) : request.decided_at ? (
          <span>{format.relativeTime(new Date(request.decided_at), now)}</span>
        ) : null}
        {request.attempt > 1 ? <span>{t('attempt', { n: request.attempt })}</span> : null}
        {request.reason && t.has(`reasons.${request.reason}`) ? (
          <span>{t(`reasons.${request.reason}`)}</span>
        ) : null}
      </div>
      {room ? (
        <p className="mb-3 text-sm text-muted-foreground">
          {projectedTool === 'naver_search_news'
            ? t('roomNewsPrivacy')
            : t(toolLabel ? 'roomClockPrivacy' : 'roomActionPrivacy')}
        </p>
      ) : null}
      <ol className="space-y-3">
        {actions.map((action, index) => (
          <ActionRow
            key={`${request.id}-${index}`}
            action={action}
            showArguments={!room}
            pending={pending}
            choice={choices[index] ?? 'reject'}
            onChoice={(choice) =>
              setChoices((current) => current.map((c, i) => (i === index ? choice : c)))
            }
            edit={edits[index] ?? ''}
            onEdit={(text) =>
              setEdits((current) => current.map((e, i) => (i === index ? text : e)))
            }
          />
        ))}
      </ol>
      {pending && actions[0]?.name === 'workflow_ask' ? (
        <div className="mt-4">
          <AskAnswerForm requestId={request.id} />
        </div>
      ) : pending ? (
        <div className="mt-4 flex flex-wrap justify-end gap-2">
          <Button
            size="sm"
            variant="outline"
            disabled={
              decide.isPending || !actions.every((a) => a.allowed_decisions.includes('reject'))
            }
            onClick={() => submit(actions.map(() => ({ type: 'reject' })))}
          >
            {t('rejectAll')}
          </Button>
          <Button
            size="sm"
            disabled={
              decide.isPending || !actions.every((a, i) => a.allowed_decisions.includes(choices[i]))
            }
            onClick={() => {
              const decisions = built()
              if (decisions === null) toast.error(t('errors.invalidArgs'))
              else submit(decisions)
            }}
          >
            {t('submit')}
          </Button>
        </div>
      ) : null}
      {href ? (
        <div className="mt-3 text-xs">
          <Link className="text-muted-foreground underline" href={href}>
            {t(room ? 'openRoom' : 'openConversation')}
          </Link>
        </div>
      ) : null}
    </SettingsSectionCard>
  )
}

function ActionRow({
  action,
  showArguments,
  pending,
  choice,
  onChoice,
  edit,
  onEdit,
}: {
  action: ApprovalAction
  showArguments: boolean
  pending: boolean
  choice: ApprovalDecisionType
  onChoice: (choice: ApprovalDecisionType) => void
  edit: string
  onEdit: (text: string) => void
}) {
  const t = useTranslations('approvals')
  const allowed = DECISION_ORDER.filter((d) => action.allowed_decisions.includes(d))
  return (
    <li className="rounded-lg border bg-background p-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <code className="text-sm font-medium">{action.name}</code>
        {pending && action.name !== 'workflow_ask' ? (
          <div
            className="flex gap-1"
            role="group"
            aria-label={t('decisionFor', { tool: action.name })}
          >
            {allowed.map((decision) => (
              <Button
                key={decision}
                size="xs"
                variant={choice === decision ? 'default' : 'outline'}
                aria-pressed={choice === decision}
                onClick={() => onChoice(decision)}
              >
                {t(`decision.${decision}`)}
              </Button>
            ))}
          </div>
        ) : null}
      </div>
      {action.description ? (
        <p className="mt-2 whitespace-pre-wrap text-xs text-muted-foreground">
          {action.description}
        </p>
      ) : null}
      {pending && choice === 'edit' ? (
        <Textarea
          className="mt-2 font-mono text-xs"
          aria-label={t('editArgs', { tool: action.name })}
          value={edit}
          onChange={(event) => onEdit(event.target.value)}
          rows={6}
        />
      ) : showArguments ? (
        <pre className="mt-2 max-h-48 overflow-auto rounded bg-muted p-2 text-xs">
          {argsText(action.args)}
        </pre>
      ) : null}
    </li>
  )
}
