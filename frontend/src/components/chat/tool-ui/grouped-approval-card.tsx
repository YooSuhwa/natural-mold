'use client'

import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { CheckIcon, ShieldCheckIcon } from 'lucide-react'
import { useTranslations } from 'next-intl'
import { useApprovalNavigation } from '../approval-navigation'
import { useHiTL } from '@/lib/chat/hitl-context'
import { canRespondToAction } from '@/lib/chat/hitl-readiness'
import { conversationGateFailureFromError } from '@/lib/chat-runs/conversation-gate-error'
import { Button } from '@/components/ui/button'
import { parseDeadline, useApprovalDeadline } from '@/lib/hooks/use-approval-deadline'
import type { Decision } from '@/lib/types'
import { MultiApprovalContext, type MultiApprovalContextValue } from './multi-approval-context'

type GroupProps = { count: number; children: ReactNode }
type SubmittedBatch = {
  readonly generation: string
  readonly slots: readonly { interruptId?: string | null; actionIndex: number }[]
}

export function GroupedApprovalCard(props: GroupProps) {
  const hitl = useHiTL()
  const [submitted, setSubmitted] = useState<SubmittedBatch>()
  const unrelated =
    hitl?.canRespondTo &&
    !submitted?.slots.some(({ interruptId, actionIndex }) =>
      hitl.canRespondTo?.(interruptId, actionIndex),
    )
  const current = hitl?.canRespond === false ? null : hitl?.approvalGeneration
  const generation = submitted && (!current || unrelated) ? submitted.generation : current
  return <ApprovalGroup key={generation} {...props} retainSubmitted={setSubmitted} />
}

function ApprovalGroup({
  count,
  children,
  retainSubmitted,
}: GroupProps & { retainSubmitted: (batch: SubmittedBatch | undefined) => void }) {
  const t = useTranslations('chat.approval')
  const recovery = useTranslations('chat.page.recovery')
  const hitl = useHiTL()
  const navigation = useApprovalNavigation()
  const canRespond = hitl?.canRespond !== false
  const approversRef = useRef(new Map<number, () => Promise<boolean>>())
  const [hasApprovers, setHasApprovers] = useState(false)
  const [resolvedActionIndexes, setResolvedActionIndexes] = useState<ReadonlySet<number>>(
    () => new Set(),
  )
  const resolvedActionIndexesRef = useRef<ReadonlySet<number>>(new Set())
  const [approvingAll, setApprovingAll] = useState(false)
  const [sending, setSending] = useState(false)
  const [completed, setCompleted] = useState(false)
  const [revisions, setRevisions] = useState<Record<number, number>>({})
  const sendingRef = useRef(false)
  const confirmed = useRef(new Set<number>())
  const [batchError, setBatchError] = useState<string>()
  const [activeActionIndex, setActiveActionIndex] = useState(0)
  const [batchGeneration, setBatchGeneration] = useState(0)
  const [retryReasons, setRetryReasons] = useState(
    new Map<number, { id?: string | null; text: string }>(),
  )
  const stagedRef = useRef(
    new Map<
      number,
      {
        readonly decision: Decision
        readonly displayText?: string
        readonly costExpiresAt?: string
        readonly interruptId?: string | null
      }
    >(),
  )
  const remainingCount = Math.max(count - resolvedActionIndexes.size, 0)
  const allActionsCompleted = remainingCount === 0

  const heading = useRef<HTMLHeadingElement>(null)
  const step = allActionsCompleted ? count : activeActionIndex
  const previousStep = useRef(step)
  useEffect(() => {
    if (step !== previousStep.current && canRespond && !completed) heading.current?.focus()
    previousStep.current = step
  }, [step, canRespond, completed])

  const [blocked, setBlockedIndexes] = useState<ReadonlySet<number>>(() => new Set())
  const setBlocked = useCallback((index: number, value: boolean) => {
    setBlockedIndexes((current) => {
      if (current.has(index) === value) return current
      const next = new Set(current)
      if (value) next.add(index)
      else next.delete(index)
      return next
    })
  }, [])
  const canSubmit = canRespond && !blocked.size
  const [stagedIds, setStagedIds] = useState<Record<number, string | null | undefined>>({})
  const [submittedIndexes, setSubmittedIndexes] = useState<ReadonlySet<number>>(new Set())
  const times = Object.entries(stagedIds).flatMap(([index, id]) => {
    if (!resolvedActionIndexes.has(+index) || submittedIndexes.has(+index)) return []
    const value = hitl?.deadlineFor?.(id, +index)
    return value === undefined ? [] : [parseDeadline(value)]
  })
  const earliest = Math.min(...times)
  const { expired } = useApprovalDeadline({
    approvalId: hitl?.approvalGeneration ?? 'batch',
    expiresAt: times.length
      ? Number.isFinite(earliest)
        ? new Date(earliest).toISOString()
        : null
      : undefined,
    active: allActionsCompleted && !completed,
  })
  const submitDecision = useCallback<MultiApprovalContextValue['submitDecision']>(
    async (actionIndex, decision, displayText, interruptId, costExpiresAt) => {
      if (
        !canRespondToAction(hitl, {
          hitl_interrupt_id: interruptId,
          hitl_action_index: actionIndex,
        })
      ) {
        throw new Error('Approval is not ready')
      }
      setBatchError(undefined)
      setStagedIds((current) => ({ ...current, [actionIndex]: interruptId }))
      stagedRef.current.set(actionIndex, { decision, displayText, interruptId, costExpiresAt })
    },
    [hitl],
  )

  const sendBatch = async () => {
    if (!canSubmit || sendingRef.current || completed || stagedRef.current.size !== count) return
    const batch = [...stagedRef.current.entries()].sort(([left], [right]) => left - right)
    for (const [index, item] of batch) {
      if (confirmed.current.has(index)) continue
      const expiry = hitl?.deadlineFor?.(item.interruptId, index)
      if (
        !canRespondToAction(hitl, {
          hitl_interrupt_id: item.interruptId,
          hitl_action_index: index,
        }) ||
        (item.costExpiresAt !== undefined && !(parseDeadline(item.costExpiresAt) > Date.now())) ||
        (expiry !== undefined && !(parseDeadline(expiry) > Date.now()))
      ) {
        hitl?.refreshPending?.()
        setBatchError(t('resumeFailed'))
        return
      }
    }
    sendingRef.current = true
    setSending(true)
    setBatchError(undefined)
    if (hitl?.approvalGeneration)
      retainSubmitted({
        generation: hitl.approvalGeneration,
        slots: batch.map(([actionIndex, item]) => ({
          actionIndex,
          interruptId: item.interruptId,
        })),
      })
    try {
      if (hitl?.registerDecision) {
        const results = await Promise.allSettled(
          batch.map(async ([index, item]) => {
            if (confirmed.current.has(index)) return
            await hitl.registerDecision?.(index, item.decision, item.displayText, item.interruptId)
            confirmed.current.add(index)
          }),
        )
        const failed = results.find((result) => result.status === 'rejected')
        if (failed) throw failed.reason
      } else {
        const display = batch
          .map(([, item]) => item.displayText)
          .filter((value): value is string => Boolean(value))
          .join(' | ')
        await hitl?.onResumeDecisions(
          batch.map(([, item]) => item.decision),
          display || undefined,
        )
      }
      if (hitl) navigation?.announce(t('allActionsCompleted'))
      setCompleted(true)
    } catch (error) {
      const gate = conversationGateFailureFromError(error)
      setSubmittedIndexes(new Set(confirmed.current))
      retainSubmitted(undefined)
      hitl?.refreshPending?.()
      sendingRef.current = false
      if (!confirmed.current.size) {
        const drafts = new Map<number, { id?: string | null; text: string }>()
        for (const [index, { decision, interruptId }] of batch) {
          if (decision.type === 'reject' && decision.message)
            drafts.set(index, { id: interruptId, text: decision.message })
        }
        setRetryReasons(drafts)
        stagedRef.current.clear()
        resolvedActionIndexesRef.current = new Set()
        setResolvedActionIndexes(new Set())
        setActiveActionIndex(0)
        setRevisions({})
        setBatchGeneration((value) => value + 1)
      }
      setBatchError(gate ? recovery(gate.notice) : t('resumeFailed'))
    } finally {
      setSending(false)
    }
  }

  const contextValue = useMemo<MultiApprovalContextValue>(
    () => ({
      completed,
      sending,
      setBlocked,
      confirmed: (index) => submittedIndexes.has(index),
      revision: (index) => revisions[index] ?? 0,
      retryReason: (index, id) => {
        const draft = retryReasons.get(index)
        return draft && draft.id === id && !revisions[index] ? draft.text : undefined
      },
      changeChoice: (index) => {
        if (sendingRef.current || confirmed.current.has(index)) return
        stagedRef.current.delete(index)
        const next = new Set(resolvedActionIndexesRef.current)
        next.delete(index)
        resolvedActionIndexesRef.current = next
        setResolvedActionIndexes(next)
        setRevisions((current) => ({ ...current, [index]: (current[index] ?? 0) + 1 }))
        setActiveActionIndex(index)
      },
      register: (idx, approve) => {
        approversRef.current.set(idx, approve)
        setHasApprovers(true)
      },
      unregister: (idx) => {
        approversRef.current.delete(idx)
        if (!approversRef.current.size) setHasApprovers(false)
      },
      resolve: (idx) => {
        const current = resolvedActionIndexesRef.current
        if (current.has(idx)) return
        const next = new Set([...current, idx])
        resolvedActionIndexesRef.current = next
        setResolvedActionIndexes(next)
        const nextActive = Array.from({ length: count }, (_, index) => index).find(
          (index) => !next.has(index),
        )
        if (nextActive !== undefined) setActiveActionIndex(nextActive)
      },
      submitDecision,
      isActive: (idx) => allActionsCompleted || idx === activeActionIndex,
    }),
    [
      activeActionIndex,
      allActionsCompleted,
      completed,
      sending,
      revisions,
      retryReasons,
      submittedIndexes,
      setBlocked,
      count,
      submitDecision,
    ],
  )

  const approveAll = useCallback(async () => {
    if (!canSubmit || approvingAll || allActionsCompleted) return
    setApprovingAll(true)
    const approvals = [...approversRef.current.entries()]
      .filter(([idx]) => !resolvedActionIndexes.has(idx))
      .map(([, approve]) => approve())
    await Promise.allSettled(approvals)
    setApprovingAll(false)
  }, [allActionsCompleted, approvingAll, canSubmit, resolvedActionIndexes])

  return (
    <MultiApprovalContext.Provider value={contextValue}>
      <div
        ref={canRespond && !completed && !expired && !sending ? navigation?.register : undefined}
        role="group"
        aria-label={t('approvalRequired')}
        tabIndex={-1}
        data-moldy-pilot="approval-chat"
        className="moldy-chat-card moldy-status-warn w-full border border-border bg-card text-foreground"
        data-testid="approval-group"
        data-hitl-total-actions={String(count)}
        data-hitl-pending-actions={String(remainingCount)}
        data-hitl-active-action={String(activeActionIndex)}
      >
        <div className="flex flex-wrap items-center gap-2 border-b border-border/60 px-4 py-3">
          <ShieldCheckIcon className="moldy-status-icon size-4" />
          <h3 ref={heading} tabIndex={-1} className="flex flex-wrap items-center gap-2">
            <span className="text-sm font-medium">
              {completed
                ? t('allActionsCompleted')
                : allActionsCompleted
                  ? t('reviewBatch')
                  : t('pendingCount', { count: remainingCount })}
            </span>
            {!allActionsCompleted ? (
              <span className="text-xs text-muted-foreground">
                {t('actionN', { index: activeActionIndex + 1, total: count })}
              </span>
            ) : null}
          </h3>
          <button
            type="button"
            onClick={() => void approveAll()}
            disabled={
              !canSubmit ||
              ((hitl?.canRespond !== undefined || hitl?.canRespondTo !== undefined) &&
                !hasApprovers) ||
              approvingAll ||
              allActionsCompleted
            }
            hidden={allActionsCompleted}
            data-testid="approval-approve-all-button"
            data-variant="solid"
            className="moldy-action-pill moldy-status-success ml-auto disabled:opacity-50"
          >
            <CheckIcon className="size-3" />
            {t('approveAll')}
          </button>
        </div>
        <div className="p-3">
          {batchError ? (
            <p role="alert" className="mb-3 text-xs text-destructive">
              {batchError}
            </p>
          ) : null}
          <div key={batchGeneration}>{children}</div>
          {allActionsCompleted && !completed && (
            <div className="mt-3 flex justify-end">
              <Button
                data-testid="approval-send-batch"
                disabled={!canSubmit || sending || expired}
                onClick={() => void sendBatch()}
              >
                {t('submitBatch')}
              </Button>
            </div>
          )}
        </div>
      </div>
    </MultiApprovalContext.Provider>
  )
}
