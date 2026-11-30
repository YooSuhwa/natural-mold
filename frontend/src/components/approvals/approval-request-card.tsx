'use client'

import { useState } from 'react'
import Link from 'next/link'
import { useFormatter, useNow, useTranslations } from 'next-intl'
import { toast } from 'sonner'

import { SettingsSectionCard } from '@/components/shared/settings-section-card'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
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

function conversationHref(request: ApprovalView): string {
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
  onDecided,
}: {
  request: ApprovalView
  /** Heading instead of the agent's name. */
  title?: string
  /** Where "open conversation" leads; `null` hides the link. Default: the request's own. */
  conversationLink?: string | null
  /** Called after the decision was accepted. */
  onDecided?: () => void
}) {
  const t = useTranslations('approvals')
  const format = useFormatter()
  const now = useNow({ updateInterval: 60_000 })
  const decide = useDecideApproval()
  const pending = request.status === 'pending'
  const [choices, setChoices] = useState<ApprovalDecisionType[]>(() =>
    request.actions.map((action) =>
      action.allowed_decisions.includes('approve') ? 'approve' : 'reject',
    ),
  )
  const [edits, setEdits] = useState<string[]>(() => request.actions.map((a) => argsText(a.args)))
  const href =
    conversationLink === undefined
      ? request.conversation_id
        ? conversationHref(request)
        : null
      : conversationLink

  const submit = (decisions: InboxDecision[]) =>
    decide.mutate(
      { id: request.id, decisions },
      {
        onSuccess: () => {
          toast.success(t('toast.decided'))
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
    <SettingsSectionCard title={title ?? (request.agent_name || t('unknownAgent'))}>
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
        {request.reason ? <span>{t(`reasons.${request.reason}`)}</span> : null}
      </div>
      <ol className="space-y-3">
        {request.actions.map((action, index) => (
          <ActionRow
            key={`${request.id}-${index}`}
            action={action}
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
      {pending && request.actions[0]?.name === 'workflow_ask' ? (
        <div className="mt-4">
          <AskAnswerForm requestId={request.id} />
        </div>
      ) : pending ? (
        <div className="mt-4 flex flex-wrap justify-end gap-2">
          <Button
            size="sm"
            variant="outline"
            disabled={decide.isPending}
            onClick={() => submit(request.actions.map(() => ({ type: 'reject' })))}
          >
            {t('rejectAll')}
          </Button>
          <Button
            size="sm"
            disabled={decide.isPending}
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
            {t('openConversation')}
          </Link>
        </div>
      ) : null}
    </SettingsSectionCard>
  )
}

function ActionRow({
  action,
  pending,
  choice,
  onChoice,
  edit,
  onEdit,
}: {
  action: ApprovalAction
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
      ) : (
        <pre className="mt-2 max-h-48 overflow-auto rounded bg-muted p-2 text-xs">
          {argsText(action.args)}
        </pre>
      )}
    </li>
  )
}
