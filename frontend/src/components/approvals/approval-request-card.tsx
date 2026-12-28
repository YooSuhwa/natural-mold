'use client'

import { ImageConsent, readCost, validCostChoices } from '@/components/approvals/image-consent'

import { ConversationRecipient } from '@/components/shared/conversation-recipient'
import { escapeWithin } from '@/lib/display/escape-within'

import { useState } from 'react'
import { hashKey } from '@tanstack/react-query'
import { ApprovalSummary } from '@/components/shared/approval-summary'
import { ApprovalTargetDetails } from '@/components/shared/approval-target-details'
import {
  approvalAction,
  publicArguments,
  editedArguments,
  privateReview,
  validField,
} from '@/lib/display/tool-labels'
import { redactSensitiveRecord } from '@/lib/chat/sensitive-display'
import { conversationGateFailure } from '@/lib/chat-runs/conversation-gate-error'
import { useRequestDecision } from '@/lib/hooks/use-request-decision'
import { ConfirmRejection } from '@/components/approvals/confirm-rejection'
import Link from 'next/link'
import { useFormatter, useNow, useTranslations } from 'next-intl'
import { toast } from 'sonner'

import { SettingsSectionCard } from '@/components/shared/settings-section-card'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import { AskAnswerForm } from '@/features/workflows/components/ask-answer-form'
import { ApiError } from '@/lib/api/client'
import type {
  ApprovalAction,
  ApprovalDecisionType,
  ApprovalView,
  InboxDecision,
} from '@/lib/types/approval'

function safeRecord(value: unknown) {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? redactSensitiveRecord(value as Record<string, unknown>)
    : {}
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

const DECISION_ORDER: readonly ApprovalDecisionType[] = ['edit', 'reject', 'approve']

interface Props {
  request: ApprovalView
  title?: string
  conversationLink?: string | null
  checkingAccess?: boolean
  onDecided?: () => void
}

export function ApprovalRequestCard(props: Props) {
  const { request } = props
  return (
    <RequestFields
      key={hashKey([
        request.id,
        request.status,
        request.attempt,
        request.policy_version,
        request.source,
        request.kind,
        request.workflow_run_id,
        request.room_id,
        request.assignment_id,
        request.actions,
        request.expires_at,
      ])}
      {...props}
    />
  )
}

function RequestFields({
  request,
  title,
  conversationLink,
  checkingAccess = false,
  onDecided,
}: Props) {
  const catalog = useTranslations('tool.catalog')
  const approval = useTranslations('chat.approval')
  const recovery = useTranslations('chat.page.recovery')
  const [answer, setAnswer] = useState('')
  const decide = useRequestDecision(request, checkingAccess)
  const { expired, formatted, isUrgent, pending } = decide
  const t = useTranslations('approvals')
  const format = useFormatter()
  const now = useNow({ updateInterval: 60_000 })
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
    : request.actions.map((action, index) => {
        if (!action.cost_required && action.cost_preview == null) return action
        const cost = readCost(action.cost_preview, index)
        return {
          ...action,
          cost_required: true,
          allowed_decisions: action.allowed_decisions.filter(
            (value) =>
              value === 'reject' ||
              (value === 'approve' &&
                validCostChoices(action.allowed_decisions) &&
                cost &&
                Date.parse(cost.expires_at) > Date.now()),
          ),
        }
      })
  const [choices, setChoices] = useState<Array<ApprovalDecisionType | null>>(() =>
    actions.map(() => null),
  )
  const [edits, setEdits] = useState<Record<string, string>[]>(() => actions.map(() => ({})))
  const reviews = actions.map((action) => {
    const args = safeRecord(action.args)
    if (
      !room &&
      request.kind === 'business' &&
      ['workflow_approval', 'workflow_ask', 'workflow_unknown_check'].includes(action.name)
    ) {
      return {
        args,
        fields: [],
        title: typeof args.title === 'string' ? args.title : t('source.workflow'),
        description: typeof args.body === 'string' ? args.body : undefined,
      }
    }
    const tool = approvalAction(
      action.name,
      args,
      catalog,
      !room && action.registered_tool,
      action.tool_label,
    )
    return {
      args,
      fields: room ? [] : publicArguments(action.name, args, catalog),
      title: room ? action.name : tool.display_name,
      description: room ? undefined : tool.description,
    }
  })
  if (checkingAccess) return <Skeleton className="h-24 w-full" />
  const heading = title ?? (request.agent_name || t(room ? 'roomRequest' : 'unknownAgent'))
  const href = approvalHref(request, conversationLink)
  if (pending && actions.some((action) => privateReview(action.name))) {
    return (
      <SettingsSectionCard title={heading}>
        {href ? (
          <Link className="underline" href={href}>
            {t('privateReviewInChat')}
          </Link>
        ) : (
          t('privateReviewInChat')
        )}
      </SettingsSectionCard>
    )
  }

  function confirmation(decisions: InboxDecision[]) {
    if (decisions.length > 1) {
      const counts = { approve: 0, edit: 0, reject: 0 }
      for (const decision of decisions) counts[decision.type]++
      return t('toast.batch', counts)
    }
    const choice = decisions[0].type
    if (room) return t(choice === 'reject' ? 'toast.roomRejected' : 'toast.roomApproved')
    if (choice === 'edit') return t('toast.edited')
    if (onlyAction?.name === 'write_file')
      return t(choice === 'reject' ? 'toast.fileRejected' : 'toast.fileApproved')
    if (onlyAction?.name === 'workflow_ask' && choice === 'approve') return t('toast.answered')
    return t(choice === 'reject' ? 'toast.rejected' : 'toast.approved')
  }

  function submit(decisions: InboxDecision[]) {
    if (
      decisions.some((d, i) => {
        const action = actions[i]
        if (!action?.allowed_decisions.includes(d.type)) return true
        if (d.type !== 'approve' || !action.cost_required) return false
        const cost = readCost(action.cost_preview, i)
        return !cost || Date.parse(cost.expires_at) <= Date.now()
      })
    )
      return
    if (request.kind === 'skill_intake_review') {
      const args = actions[0]?.args
      if (
        !args ||
        typeof args !== 'object' ||
        !('decision_digest' in args) ||
        typeof args.decision_digest !== 'string' ||
        decisions.length !== 1
      )
        return
      decisions = [{ ...decisions[0], decision_digest: args.decision_digest }]
    }
    decide.submit(decisions, {
      onSuccess: () => {
        toast.success(confirmation(decisions))
        onDecided?.()
      },
      onError: (error) => {
        const code = error instanceof ApiError ? error.code : ''
        if (code === 'approval_stale' || code === 'approval_expired') {
          setChoices(actions.map(() => null))
          setEdits(actions.map(() => ({})))
        }
        const known = [
          'approval_stale',
          'approval_expired',
          'approval_in_chat',
          'approval_busy',
          'approval_check_unavailable',
          'REDACTED_EDIT_REQUIRES_REPLACEMENT',
          'agent_emergency_stopped',
        ]
        const gate = conversationGateFailure(code)
        toast.error(
          gate
            ? recovery(gate.notice)
            : t(known.includes(code) ? `errors.${code}` : 'errors.generic'),
        )
      },
    })
  }

  const build = (): InboxDecision[] | null => {
    if (!pending || !actions.length) return null
    const decisions: InboxDecision[] = []
    for (const [i, choice] of choices.entries()) {
      if (!choice || !actions[i].allowed_decisions.includes(choice)) return null
      if (choice !== 'edit') {
        decisions.push({ type: choice })
        continue
      }
      const review = reviews[i]
      const args = editedArguments(review.args, review.fields, edits[i])
      if (!args) return null
      decisions.push({ type: 'edit', edited_action: { args } })
    }
    return decisions
  }
  const built = build()
  const single = !!onlyAction && !room
  const direct =
    single &&
    request.kind === 'tool' &&
    reviews[0].fields.some(
      (field) =>
        ['to', 'file_path', 'path', 'query'].includes(field.field) &&
        validField(field, field.value),
    )
  return (
    <SettingsSectionCard title={heading}>
      <div className="mb-3 flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
        <Badge variant="outline">{t(`source.${request.source}`)}</Badge>
        <Badge variant={pending ? 'secondary' : 'outline'}>{t(`status.${request.status}`)}</Badge>
        {request.decided_at ? (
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
      {request.status === 'pending' && expired && (
        <p role="status">
          {approval(decide.invalid ? 'deadlineUnknown' : 'expired')} ·{' '}
          {approval('checkingDeadline')}
        </p>
      )}
      <ol className="space-y-3">
        {actions.map((action, index) => {
          const review = reviews[index]
          const editing = choices[index] === 'edit'
          const choose = (choice: ApprovalDecisionType | null) => {
            setChoices((current) => current.map((previous, i) => (i === index ? choice : previous)))
            setEdits((current) => current.map((previous, i) => (i === index ? {} : previous)))
          }
          const cost = readCost(action.cost_preview, index)
          const allowed = DECISION_ORDER.filter(
            (d) =>
              action.allowed_decisions.includes(d) &&
              (d !== 'edit' || review.fields.some((field) => field.editable)),
          )
          return (
            <li key={index} className="space-y-2 rounded-lg border bg-background p-3">
              <div
                role="group"
                aria-label={review.title}
                {...escapeWithin(
                  editing && !decide.isPending
                    ? (row) => {
                        choose(null)
                        requestAnimationFrame(() =>
                          row.querySelector<HTMLButtonElement>('[data-edit]')?.focus(),
                        )
                      }
                    : undefined,
                )}
              >
                {!room && pending && action.name === 'send_to_conversation' && (
                  <ConversationRecipient id={review.args.conversation_id} />
                )}
                {!room && <ApprovalTargetDetails {...action} />}
                {action.cost_required && <ImageConsent cost={cost} />}
                <ApprovalSummary
                  title={review.title}
                  description={review.description}
                  fields={review.fields}
                  onChange={
                    editing && pending && !decide.isPending
                      ? (next) =>
                          setEdits((current) =>
                            current.map((prev, i) => (i === index ? next : prev)),
                          )
                      : undefined
                  }
                  edits={edits[index]}
                />
                {pending && index === 0 && (
                  <div role="timer" aria-live="off" className="mt-2 text-xs tabular-nums">
                    {approval('expiresIn')} {formatted}
                  </div>
                )}
                {pending && action.name !== 'workflow_ask' && (
                  <div
                    className="mt-3 flex flex-wrap gap-2"
                    role="group"
                    aria-label={t('decisionFor', { tool: review.title })}
                  >
                    {editing ? (
                      <Button
                        variant="outline"
                        size="sm"
                        disabled={decide.isPending}
                        onClick={(event) => {
                          const row = event.currentTarget.closest('li')
                          choose(null)
                          requestAnimationFrame(() =>
                            row?.querySelector<HTMLButtonElement>('[data-edit]')?.focus(),
                          )
                        }}
                      >
                        {approval('approvalCancel')}
                      </Button>
                    ) : (
                      allowed.map((value) =>
                        single && value === 'reject' ? (
                          <ConfirmRejection
                            key={value}
                            subject={[
                              heading,
                              review.title,
                              ...review.fields
                                .filter(({ field }) => field === 'path' || field === 'file_path')
                                .map(({ value }) => value),
                            ].join('\n')}
                            reason={decide.rejectionReason}
                            label={t('decision.reject')}
                            busy={decide.isPending}
                            onConfirm={(message) =>
                              submit([message ? { type: 'reject', message } : { type: 'reject' }])
                            }
                          />
                        ) : (
                          <Button
                            key={value}
                            size="sm"
                            disabled={decide.isPending}
                            data-edit={value === 'edit' ? '' : undefined}
                            variant={choices[index] === value ? 'default' : 'outline'}
                            aria-pressed={
                              direct && value === 'approve' ? undefined : choices[index] === value
                            }
                            onClick={() =>
                              direct && value === 'approve'
                                ? submit([{ type: 'approve' }])
                                : choose(value)
                            }
                          >
                            {value === 'approve' && cost
                              ? approval(cost.items.length === 2 ? 'approvePair' : 'approveOne')
                              : t(`decision.${value}`)}
                          </Button>
                        ),
                      )
                    )}
                  </div>
                )}
              </div>
            </li>
          )
        })}
      </ol>
      {pending && decide.unconfirmed && <p role="alert">{approval('unconfirmed')}</p>}
      {pending && isUrgent && <p>{approval('oneMinute')}</p>}
      {pending &&
      actions[0]?.name === 'workflow_ask' &&
      request.kind === 'business' &&
      decide.canChoose('approve') ? (
        <div className="mt-4">
          <AskAnswerForm
            answer={answer}
            setAnswer={setAnswer}
            busy={decide.isPending}
            onAnswer={(message) => submit([{ type: 'approve', message }])}
          />
        </div>
      ) : pending && (!direct || choices.includes('edit')) ? (
        <div className="mt-4 flex flex-wrap justify-end gap-2">
          {!single &&
            !choices.includes('edit') &&
            actions.length > 0 &&
            actions.every((action) => action.allowed_decisions.includes('reject')) && (
              <Button
                size="sm"
                variant="outline"
                disabled={decide.isPending}
                onClick={() => setChoices(actions.map(() => 'reject'))}
              >
                {t('rejectAll')}
              </Button>
            )}
          <Button
            size="sm"
            variant="outline"
            disabled={decide.isPending || !built}
            onClick={() => {
              if (built) submit(built)
            }}
          >
            {single && choices.includes('edit') ? approval('editAndApprove') : t('submit')}
          </Button>
        </div>
      ) : null}
      {href ? (
        <div className="mt-3 text-xs">
          <Link
            className="inline-flex min-h-6 min-w-6 items-center text-muted-foreground underline pointer-coarse:min-h-11 pointer-coarse:min-w-11"
            href={href}
          >
            {t(room ? 'openRoom' : 'openConversation')}
          </Link>
        </div>
      ) : null}
    </SettingsSectionCard>
  )
}
