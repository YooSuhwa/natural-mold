'use client'

import { ImageConsent, readCost, validCostChoices } from '@/components/approvals/image-consent'

import { useApprovalNavigation } from '../approval-navigation'
import { ConversationRecipient } from '@/components/shared/conversation-recipient'
import { escapeWithin } from '@/lib/display/escape-within'

import { z } from 'zod'
import { useVerifiedConversationTitle } from '@/lib/hooks/use-verified-conversation-title'
import { useState, useCallback, useEffect, useLayoutEffect, useId, useMemo, useRef } from 'react'
import type { ToolCallMessagePartProps } from '@assistant-ui/react'
import { ShieldCheckIcon, CheckIcon, XIcon, PencilIcon, Loader2Icon } from 'lucide-react'
import { useTranslations } from 'next-intl'
import { cn } from '@/lib/utils'
import { toApprove, toEdit, toReject } from '@/lib/chat/decision-mappers'
import { useHiTL } from '@/lib/chat/hitl-context'
import { canRespondToAction, useApprovalGeneration } from '@/lib/chat/hitl-readiness'
import { conversationGateFailureFromError } from '@/lib/chat-runs/conversation-gate-error'
import { useMultiApproval } from './multi-approval-context'
import { redactSensitiveRecord } from '@/lib/chat/sensitive-display'
import { ApprovalSummary } from '@/components/shared/approval-summary'
import { ApprovalTargetDetails } from '@/components/shared/approval-target-details'
import {
  approvalAction,
  editedArguments,
  privateReview,
  publicArguments,
} from '@/lib/display/tool-labels'
import { Button } from '@/components/ui/button'
import Link from 'next/link'
import { useApprovalDeadline, parseDeadline } from '@/lib/hooks/use-approval-deadline'
import type { Decision as StandardDecision } from '@/lib/types'
import { CountdownBadge } from './countdown-badge'
import { ConversationGrantButton } from '@/features/tool-approval/components/conversation-tool-grants'

interface ApprovalArgs {
  tool_name?: string
  tool_args?: Record<string, unknown>
  description?: string
  message?: string
  timeout_seconds?: number
  approval_id?: string
  hitl_action_index?: number
  hitl_total_actions?: number
  hitl_interrupt_id?: string | null
  allowed_decisions?: StandardDecision['type'][]
  session_consent_eligible?: boolean
  cost_required?: boolean
  cost_preview?: unknown
  registered_tool?: boolean
  tool_label?: string
  account_label?: string
  destination?: string
  approval_reason?: string
}

type Decision = 'approved' | 'modified' | 'rejected'

interface ApprovalResult {
  decision: Decision
  modified_args?: Record<string, unknown>
  reason?: string
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function parseApprovalResult(result: unknown): ApprovalResult | null {
  const value =
    typeof result === 'string'
      ? (() => {
          try {
            const parsed: unknown = JSON.parse(result)
            return parsed
          } catch {
            return null
          }
        })()
      : result
  if (!isRecord(value)) return null
  const decision = value.decision
  if (decision !== 'approved' && decision !== 'modified' && decision !== 'rejected') return null
  const modifiedArgs = isRecord(value.modified_args) ? value.modified_args : undefined
  const reason = typeof value.reason === 'string' ? value.reason : undefined
  return {
    decision,
    ...(modifiedArgs ? { modified_args: modifiedArgs } : {}),
    ...(reason ? { reason } : {}),
  }
}

function addApprovalResultIfSupported(
  addResult: (result: unknown) => void,
  result: ApprovalResult,
): boolean {
  try {
    addResult(result)
    return true
  } catch {
    return false
  }
}

function toDecision(
  d: Decision,
  response: ApprovalResult,
  toolName: string | undefined,
  options?: { sessionScope?: boolean },
): StandardDecision {
  switch (d) {
    case 'approved':
      return toApprove(options)
    case 'modified':
      return toEdit(
        toolName
          ? { name: toolName, args: response.modified_args ?? {} }
          : { args: response.modified_args ?? {} },
      )
    case 'rejected':
      return toReject(response.reason)
  }
}

function useDecisionStyles() {
  const t = useTranslations('chat.approval')
  return {
    approved: {
      tone: 'moldy-status-success',
      icon: CheckIcon,
      iconColor: 'moldy-status-icon',
      textColor: 'moldy-status-text',
      label: t('approved'),
    },
    modified: {
      tone: 'moldy-status-info',
      icon: PencilIcon,
      iconColor: 'moldy-status-icon',
      textColor: 'moldy-status-text',
      label: t('editApproved'),
    },
    rejected: {
      tone: 'moldy-status-danger',
      icon: XIcon,
      iconColor: 'moldy-status-icon',
      textColor: 'moldy-status-text',
      label: t('rejected'),
    },
  } as const
}

export function AgUiApprovalBadge({ decision }: { decision: 'approve' | 'edit' | 'reject' }) {
  const outcome = { approve: 'approved', edit: 'modified', reject: 'rejected' } as const
  return <ApprovalBadge result={{ decision: outcome[decision] }} />
}

function ApprovalBadge({ result }: { result: unknown }) {
  const styles = useDecisionStyles()
  const navigation = useApprovalNavigation()
  const parsed = parseApprovalResult(result)
  if (!parsed) return null
  const style = styles[parsed.decision]
  const Icon = style.icon

  return (
    <div
      className={cn(
        'moldy-status-surface moldy-status-card flex items-center gap-2 text-xs',
        style.tone,
      )}
    >
      <Icon className={cn('size-3.5 shrink-0', style.iconColor)} />
      <span role={navigation ? undefined : 'status'} className={cn('font-medium', style.textColor)}>
        {style.label}
      </span>
    </div>
  )
}

export function ApprovalCard(props: ToolCallMessagePartProps<ApprovalArgs, unknown>) {
  return <ApprovalForm {...props} />
}

type ApprovalFormProps = Pick<
  ToolCallMessagePartProps<ApprovalArgs, unknown>,
  'args' | 'status' | 'result'
> & {
  addResult?: (result: unknown) => void
  showConversationGrant?: boolean
}

export function ApprovalForm(props: ApprovalFormProps) {
  const hitl = useHiTL()
  const canRespond = canRespondToAction(hitl, props.args)
  const generation = useApprovalGeneration(canRespond ? hitl : null)
  const multi = useMultiApproval()
  const revision = multi?.revision(props.args?.hitl_action_index ?? -1)
  const key = JSON.stringify([generation, revision])
  if (
    canRespond &&
    multi &&
    !multi.completed &&
    typeof props.args?.hitl_action_index === 'number' &&
    props.args.tool_name === 'send_to_conversation' &&
    props.status.type !== 'complete' &&
    props.status.type !== 'running' &&
    props.result == null
  ) {
    const id = z.uuid().safeParse(redactSensitiveRecord(props.args.tool_args ?? {}).conversation_id)
    if (id.success) return <RecipientFields key={key} {...props} id={id.data} />
    return <ApprovalFields key={key} {...props} canRespond recipient={null} />
  }
  return <ApprovalFields key={key} {...props} canRespond={canRespond} />
}

function RecipientFields({ id, ...props }: ApprovalFormProps & { id: string }) {
  const title = useVerifiedConversationTitle(id)
  const recipient = useMemo(() => (title ? { id, title } : null), [id, title])
  return <ApprovalFields {...props} canRespond recipient={recipient} />
}

function ApprovalFields({
  args,
  result,
  status,
  addResult,
  showConversationGrant = true,
  canRespond: permitted,
  recipient,
}: ApprovalFormProps & { canRespond: boolean; recipient?: { id: string; title: string } | null }) {
  const inbox = useTranslations('chat.inboxMessage')
  const t = useTranslations('chat.approval')
  const recovery = useTranslations('chat.page.recovery')
  const styles = useDecisionStyles()
  const navigation = useApprovalNavigation()
  const hitl = useHiTL()
  const multi = useMultiApproval()
  const [rejectReason, setRejectReason] = useState(() =>
    permitted
      ? (multi?.retryReason?.(args?.hitl_action_index ?? -1, args?.hitl_interrupt_id) ?? '')
      : '',
  )
  const [decision, setDecision] = useState<Decision | null>(rejectReason ? 'rejected' : null)
  const catalog = useTranslations('tool.catalog')
  const [edits, setEdits] = useState<Record<string, string>>({})
  const toolArgs = useMemo(() => redactSensitiveRecord(args?.tool_args ?? {}), [args?.tool_args])
  const fields = useMemo(
    () => publicArguments(args?.tool_name, toolArgs, catalog),
    [args?.tool_name, toolArgs, catalog],
  )
  const draft = useMemo(() => editedArguments(toolArgs, fields, edits), [toolArgs, fields, edits])
  const locked = useRef(false)
  const editTrigger = useRef<HTMLButtonElement>(null)
  const rejectTrigger = useRef<HTMLButtonElement>(null)
  const panel = useRef<HTMLDivElement>(null)
  const [showEdit, setShowEdit] = useState(false)
  const [submitting, setSubmitting] = useState(false)
  const [resumeError, setResumeError] = useState<string | null>(null)
  const [localResult, setLocalResult] = useState<ApprovalResult | null>(null)
  const [consentSession, setConsentSession] = useState(false)

  const fallbackId = useId()
  const approvalId = args?.approval_id ?? `approval-${fallbackId}`

  const isPending = status.type !== 'complete' && status.type !== 'running' && result == null
  const paid = args?.cost_required === true || args?.cost_preview != null
  const cost = readCost(args?.cost_preview, args?.hitl_action_index)
  const validPayment = !!cost && validCostChoices(args?.allowed_decisions)
  const [reviewedCost, setReviewedCost] = useState<string | null>(null)
  const quote = paid ? JSON.stringify(cost) : null
  const deadline = hitl?.deadlineFor?.(args?.hitl_interrupt_id, args?.hitl_action_index)
  const expiresAt =
    cost &&
    (deadline === undefined || (deadline && Date.parse(cost.expires_at) < Date.parse(deadline)))
      ? cost.expires_at
      : deadline
  const { expired, invalid, isUrgent, formatted, hasDeadline } = useApprovalDeadline({
    approvalId,
    expiresAt,
    onExpire: hitl?.refreshPending,
    active: permitted && isPending && (!localResult || (!!multi && !multi.completed)),
  })
  const canRespond = permitted && !expired
  const grouped = Boolean(multi) && typeof args?.hitl_action_index === 'number'
  const actionIndex = args?.hitl_action_index
  const [reviewed, setReviewed] = useState<typeof recipient>()
  const recipientBlocked =
    grouped &&
    isPending &&
    args.tool_name === 'send_to_conversation' &&
    !multi?.completed &&
    !multi?.confirmed(actionIndex ?? -1) &&
    localResult?.decision !== 'rejected' &&
    (!recipient ||
      (reviewed && (reviewed.id !== recipient.id || reviewed.title !== recipient.title)))
  const changedQuote =
    localResult?.decision === 'approved' && (reviewedCost !== quote || (paid && !validPayment))
  const blockBatch =
    recipientBlocked ||
    (grouped &&
      isPending &&
      !multi?.completed &&
      !multi?.confirmed(actionIndex ?? -1) &&
      ((paid && !localResult) || changedQuote || (paid && expired)))
  const setBlocked = multi?.setBlocked
  useLayoutEffect(() => {
    if (!blockBatch || !setBlocked || typeof actionIndex !== 'number') return
    setBlocked(actionIndex, true)
    return () => setBlocked(actionIndex, false)
  }, [actionIndex, blockBatch, setBlocked])
  const destination =
    grouped && args.tool_name === 'send_to_conversation' && permitted ? (
      <div className="wrap-anywhere text-sm font-medium">
        {recipient && <p>{inbox('destination', { title: recipient.title })}</p>}
        {recipientBlocked && (
          <p role="status">
            {t('recipientUnavailable')}{' '}
            <Link className="underline" href="/approvals">
              {t('reviewInbox')}
            </Link>
          </p>
        )}
      </div>
    ) : null
  const groupedActive = !grouped || multi?.isActive(actionIndex ?? -1) === true
  const cardTestId = typeof actionIndex === 'number' ? `approval-action-${actionIndex}` : undefined
  const totalActions =
    typeof args?.hitl_total_actions === 'number' ? String(args.hitl_total_actions) : undefined

  const resumeDecision = useCallback(
    async (standardDecision: StandardDecision, displayText?: string) => {
      if (grouped && multi && typeof actionIndex === 'number') {
        await multi.submitDecision(
          actionIndex,
          standardDecision,
          displayText,
          args?.hitl_interrupt_id,
          cost?.expires_at,
        )
        return
      }
      if (typeof args?.hitl_action_index === 'number' && hitl?.registerDecision) {
        await hitl.registerDecision(
          args.hitl_action_index,
          standardDecision,
          displayText,
          args.hitl_interrupt_id,
        )
        return
      }
      await hitl?.onResumeDecisions([standardDecision], displayText)
    },
    [actionIndex, args, cost?.expires_at, grouped, hitl, multi],
  )

  const canEdit =
    !paid && !!args?.allowed_decisions?.includes('edit') && fields.some((field) => field.editable)
  const rejecting = decision === 'rejected'
  const reviewing = showEdit || rejecting
  const [restoreFocus, setRestoreFocus] = useState<'edit' | 'reject' | null>(null)
  function cancelReview() {
    setRestoreFocus(showEdit ? 'edit' : 'reject')
    setShowEdit(false)
    setDecision(null)
    setEdits({})
    setRejectReason('')
    setResumeError(null)
  }
  useEffect(() => {
    if (!reviewing && restoreFocus) {
      const control = restoreFocus === 'edit' ? editTrigger : rejectTrigger
      control.current?.focus()
    }
  }, [reviewing, restoreFocus])
  useLayoutEffect(() => {
    if (reviewing && !submitting)
      panel.current?.querySelector<HTMLElement>('input:not([type="checkbox"]),textarea')?.focus()
  }, [reviewing, submitting])
  const handleDecision = useCallback(
    async (d: Decision) => {
      if (!canRespond || !isPending || submitting || localResult !== null) return false
      if (locked.current || (expiresAt !== undefined && !(parseDeadline(expiresAt) > Date.now())))
        return false
      if (d !== 'rejected' && (recipientBlocked || (paid && (!validPayment || d !== 'approved'))))
        return false
      if (d === 'modified' && !draft) return false
      locked.current = true
      setResumeError(null)
      setDecision(d)
      setSubmitting(true)

      const reason = d === 'rejected' ? rejectReason : undefined
      const response: ApprovalResult = { decision: d }
      const resumeResponse: ApprovalResult = { decision: d }

      if (reason) {
        response.reason = reason
        resumeResponse.reason = reason
      }

      if (d === 'modified' && draft) {
        if (!privateReview(args?.tool_name)) response.modified_args = draft
        resumeResponse.modified_args = draft
      }

      const standardDecision = toDecision(d, resumeResponse, args?.tool_name, {
        sessionScope: !paid && args?.session_consent_eligible === true && consentSession,
      })
      try {
        await resumeDecision(standardDecision, styles[d].label)
      } catch (error) {
        const gate = conversationGateFailureFromError(error)
        locked.current = false
        hitl?.refreshPending?.()
        setResumeError(gate ? recovery(gate.notice) : t('resumeFailed'))
        setSubmitting(false)
        setDecision(d === 'rejected' ? d : null)
        return false
      }
      if (!grouped && hitl) navigation?.announce(styles[d].label)
      if (!grouped && addResult) addApprovalResultIfSupported(addResult, response)
      if (recipient && d !== 'rejected') setReviewed(recipient)
      setEdits({})
      if (grouped && d === 'approved') setReviewedCost(quote)
      setLocalResult(response)
      setSubmitting(false)
      return true
    },
    [
      addResult,
      navigation,
      grouped,
      hitl,
      expiresAt,
      canRespond,
      isPending,
      submitting,
      localResult,
      recipient,
      recipientBlocked,
      rejectReason,
      draft,
      t,
      recovery,
      styles,
      args,
      resumeDecision,
      consentSession,
      paid,
      validPayment,
      quote,
      setReviewedCost,
    ],
  )

  const visibleResult = result ?? localResult

  useEffect(() => {
    if (
      grouped &&
      multi &&
      typeof actionIndex === 'number' &&
      (status.type === 'complete' || visibleResult !== null)
    ) {
      multi.resolve(actionIndex)
    }
  }, [actionIndex, grouped, multi, status.type, visibleResult])

  const onInteract = useCallback(() => setResumeError(null), [])

  const allowedDecisions = useMemo(
    () => new Set(args?.allowed_decisions ?? []),
    [args?.allowed_decisions],
  )
  const noReviewConfig = Array.isArray(args?.allowed_decisions) && allowedDecisions.size === 0
  const canApprove =
    (!paid || (validPayment && !expired)) &&
    !recipientBlocked &&
    !noReviewConfig &&
    (allowedDecisions.size === 0 || allowedDecisions.has('approve'))
  const canReject =
    !noReviewConfig && (allowedDecisions.size === 0 || allowedDecisions.has('reject'))

  useEffect(() => {
    const idx = args?.hitl_action_index
    if (
      !grouped ||
      !multi ||
      typeof idx !== 'number' ||
      !canRespond ||
      paid ||
      !canApprove ||
      localResult !== null ||
      decision !== null ||
      showEdit
    ) {
      return
    }
    multi.register(idx, () => handleDecision('approved'))
    return () => multi.unregister(idx)
  }, [
    grouped,
    multi,
    canRespond,
    canApprove,
    paid,
    localResult,
    decision,
    showEdit,
    args?.hitl_action_index,
    handleDecision,
  ])

  if (
    grouped &&
    multi &&
    localResult &&
    !multi.completed &&
    typeof actionIndex === 'number' &&
    status.type !== 'complete'
  ) {
    if (!permitted) return null
    const label = approvalAction(
      args?.tool_name,
      toolArgs,
      catalog,
      args?.registered_tool,
      args?.tool_label,
    )
    const selection =
      localResult.decision === 'approved'
        ? 'approve'
        : localResult.decision === 'modified'
          ? 'editAndApprove'
          : 'reject'
    return (
      <div className="space-y-2 border-b py-3" data-testid={cardTestId} hidden={!groupedActive}>
        {destination}
        {permitted && <ApprovalTargetDetails {...args} />}
        {paid && <ImageConsent cost={cost} />}
        {changedQuote && <p role="alert">{t('quoteChanged')}</p>}
        <ApprovalSummary
          title={label.display_name}
          description={label.description}
          fields={publicArguments(args?.tool_name, localResult.modified_args ?? toolArgs, catalog)}
        />
        {hasDeadline && (
          <CountdownBadge
            formatted={formatted}
            isUrgent={isUrgent}
            expired={expired}
            label={t('expiresIn')}
            expiredLabel={t('expired')}
          />
        )}
        <div className="flex items-center justify-between gap-2">
          <span className="text-sm font-medium">{t(selection)}</span>
          <Button
            variant="outline"
            size="sm"
            disabled={expired || multi.sending || multi.confirmed(actionIndex)}
            onClick={() => multi.changeChoice(actionIndex)}
          >
            {t('changeChoice', { number: actionIndex + 1 })}
          </Button>
        </div>
      </div>
    )
  }
  if (status.type === 'complete' || visibleResult !== null) {
    if (!parseApprovalResult(visibleResult)) return null
    const badge = <ApprovalBadge result={visibleResult} />
    if (!grouped) return badge
    return (
      <div
        data-testid={cardTestId}
        data-hitl-total-actions={totalActions}
        data-hitl-active={groupedActive ? 'true' : 'false'}
        hidden={!groupedActive}
        className={cn('w-full', !groupedActive && 'hidden')}
      >
        {badge}
      </div>
    )
  }

  if (status.type === 'running') {
    return (
      <div className="moldy-chat-card flex items-center gap-2 px-3 py-2 text-xs">
        <Loader2Icon className="size-3.5 animate-spin text-primary-strong-text" />
        <span className="text-muted-foreground">{t('preparing')}</span>
      </div>
    )
  }

  if (!permitted)
    return (
      <div role="status" className="p-4 text-sm text-muted-foreground">
        {t('preparing')}
      </div>
    )
  const tool = approvalAction(
    args?.tool_name,
    toolArgs,
    catalog,
    args?.registered_tool,
    args?.tool_label,
  )
  const timer = hasDeadline && permitted && (
    <CountdownBadge
      formatted={formatted}
      isUrgent={isUrgent}
      expired={expired}
      label={t('expiresIn')}
      expiredLabel={invalid ? t('deadlineUnknown') : t('expired')}
      className="ml-auto"
    />
  )
  const body = expired ? (
    <div className="space-y-2 p-4">
      {timer}
      <p role="status">{t('checkingDeadline')}</p>
      <Link className="text-sm underline" href="/approvals">
        {t('reviewInbox')}
      </Link>
    </div>
  ) : (
    <div
      ref={panel}
      className="space-y-3 p-4"
      {...escapeWithin(reviewing && !submitting ? cancelReview : undefined)}
    >
      {destination}
      {permitted && <ApprovalTargetDetails {...args} />}
      {paid && <ImageConsent cost={cost} />}
      {!grouped && permitted && args?.tool_name === 'send_to_conversation' && (
        <ConversationRecipient id={toolArgs.conversation_id} />
      )}
      <ApprovalSummary
        title={tool.display_name}
        description={tool.description}
        fields={fields}
        privateInput={privateReview(args?.tool_name)}
        edits={edits}
        onChange={showEdit && !submitting ? setEdits : undefined}
      />
      {timer}
      {decision === 'rejected' && !submitting && (
        <textarea
          aria-label={t('rejectReasonLabel')}
          value={rejectReason}
          disabled={!canRespond}
          onChange={(e) => {
            setRejectReason(e.target.value)
            onInteract()
          }}
          placeholder={t('rejectReasonPlaceholder')}
          className="moldy-field-status moldy-status-danger w-full resize-none rounded-lg border bg-background px-3 py-2 text-xs outline-hidden placeholder:text-muted-foreground"
          rows={2}
        />
      )}

      {resumeError && (
        <p role="alert" className="mt-1 text-xs text-destructive">
          {resumeError}
        </p>
      )}

      {!paid &&
        args?.session_consent_eligible === true &&
        canApprove &&
        !reviewing &&
        !submitting && (
          <div className="flex items-center gap-2 text-xs text-muted-foreground">
            <input
              id={`${approvalId}-session-consent`}
              type="checkbox"
              aria-label={t('allowForSession')}
              checked={consentSession}
              disabled={!canRespond}
              onChange={(e) => {
                setConsentSession(e.target.checked)
                onInteract()
              }}
              data-testid="approval-session-consent"
              className="size-3.5 accent-primary"
            />
            <label htmlFor={`${approvalId}-session-consent`} className="cursor-pointer">
              {t('allowForSession')}
            </label>
          </div>
        )}

      {!paid && showConversationGrant && canRespond && canApprove && !reviewing && !submitting ? (
        <ConversationGrantButton tool={args?.tool_name} />
      ) : null}

      {noReviewConfig && (
        <p data-testid="approval-no-review-config" className="text-xs text-muted-foreground">
          {t('noReviewConfig')}
        </p>
      )}

      {!submitting ? (
        <div className="flex flex-wrap items-center justify-end gap-2">
          {reviewing && (
            <Button variant="outline" onClick={cancelReview}>
              {t('approvalCancel')}
            </Button>
          )}
          {canEdit &&
            !rejecting &&
            (!showEdit ? (
              <button
                type="button"
                ref={editTrigger}
                onClick={() => {
                  setShowEdit(true)
                  setEdits({})
                }}
                disabled={!canRespond}
                data-variant="outline"
                className="moldy-action-pill moldy-status-info"
              >
                <PencilIcon className="size-3" />
                {t('edit')}
              </button>
            ) : (
              <button
                type="button"
                onClick={() => handleDecision('modified')}
                disabled={!canRespond || !draft}
                data-variant="solid"
                className="moldy-action-pill moldy-status-info"
              >
                <PencilIcon className="size-3" />
                {t('editAndApprove')}
              </button>
            ))}

          {canReject &&
            !showEdit &&
            (decision !== 'rejected' ? (
              <button
                type="button"
                ref={rejectTrigger}
                onClick={() => setDecision('rejected')}
                disabled={!canRespond}
                data-variant="outline"
                className="moldy-action-pill moldy-status-danger"
              >
                <XIcon className="size-3" />
                {t('reject')}
              </button>
            ) : (
              <button
                type="button"
                onClick={() => handleDecision('rejected')}
                disabled={!canRespond}
                data-variant="solid"
                className="moldy-action-pill moldy-status-danger"
              >
                <XIcon className="size-3" />
                {t('rejectConfirm')}
              </button>
            ))}
          {canApprove && !reviewing && (
            <button
              type="button"
              onClick={() => handleDecision('approved')}
              disabled={!canRespond}
              data-testid="approval-approve-button"
              data-variant="solid"
              className="moldy-action-pill moldy-status-success"
            >
              <CheckIcon className="size-3" />
              {cost ? t(cost.items.length === 2 ? 'approvePair' : 'approveOne') : t('approve')}
            </button>
          )}
        </div>
      ) : (
        <div className="flex items-center gap-2 text-xs text-muted-foreground">
          <Loader2Icon className="size-3 animate-spin" />
          {t('processing')}
        </div>
      )}
      {!fields.length && !reviewing && !submitting && (
        <Link
          className="inline-flex min-h-6 items-center text-sm underline pointer-coarse:min-h-11"
          href="/approvals"
        >
          {t('reviewInbox')}
        </Link>
      )}
    </div>
  )

  if (grouped) {
    return (
      <div
        data-testid={cardTestId}
        data-hitl-total-actions={totalActions}
        data-hitl-active={groupedActive ? 'true' : 'false'}
        hidden={!groupedActive}
        className={cn('moldy-chat-card w-full', !groupedActive && 'hidden')}
      >
        {body}
      </div>
    )
  }

  return (
    <div
      ref={canRespond && !submitting ? navigation?.register : undefined}
      role="group"
      aria-label={t('approvalRequired')}
      tabIndex={-1}
      data-moldy-pilot="approval-chat"
      className="moldy-chat-card moldy-status-warn w-full border border-border bg-card text-foreground"
      data-testid={cardTestId}
      data-hitl-total-actions={totalActions}
    >
      <div className="flex items-center gap-2 border-b border-border/60 px-4 py-3">
        <ShieldCheckIcon className="moldy-status-icon size-4" />
        <span className="text-sm font-medium">{t('approvalRequired')}</span>
      </div>
      {body}
    </div>
  )
}
