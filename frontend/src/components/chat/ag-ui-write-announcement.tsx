'use client'

import { useCallback, useEffect, useRef, useState, type RefObject } from 'react'
import { useTranslations } from 'next-intl'
import type { SubmittedApproval } from '@/lib/ag-ui/chat-actions-interrupts'
import type { AgUiChatSession, AgUiChatSessionState } from '@/lib/ag-ui/chat-history'
import { approvalDecisionsForMessage, indexApprovalDecisions } from '@/lib/ag-ui/approval-decisions'
import { useApprovalNavigation } from './approval-navigation'

type Pending = SubmittedApproval & {
  threadId: string
  issuerPhysicalRunId: string
  failedPhysicalRunId: string | null
  runId: string
  policy?: string
}

function recorded(state: AgUiChatSessionState, pending: Pending) {
  const wire = state.snapshot
  if (
    !wire ||
    wire.threadId !== pending.threadId ||
    wire.outputPolicyVersion !== pending.policy ||
    state.readDenied ||
    state.readPaused ||
    state.activeRunId ||
    state.terminalRunId !== pending.runId ||
    wire.runId !== pending.runId ||
    wire.runStatus !== 'failed' ||
    wire.errorCode !== 'recovery_effect_unconfirmed' ||
    !wire.failedPhysicalRunId ||
    wire.latestPhysicalRunId !== wire.failedPhysicalRunId ||
    wire.failedPhysicalRunId === pending.issuerPhysicalRunId ||
    (pending.failedPhysicalRunId && wire.failedPhysicalRunId !== pending.failedPhysicalRunId) ||
    (wire.selectedPhysicalRunId && wire.selectedPhysicalRunId !== wire.failedPhysicalRunId)
  )
    return false
  const decisions = wire.approvalDecisions ?? []
  const receipt = decisions.find(
    (row) =>
      row.physicalRunId === pending.issuerPhysicalRunId &&
      row.interruptId === pending.interruptId &&
      row.actionIndex === 0 &&
      row.decision === pending.decision &&
      !row.subagentRunId,
  )
  if (!receipt || (pending.toolCallId && pending.toolCallId !== receipt.toolCallId)) return false
  const message = wire.messages.find((m) => m.id === receipt.messageId && !m.subagentRunId)
  const link = wire.messageLinks.find((m) => m.messageId === receipt.messageId && !m.subagentRunId)
  if (
    !link?.unconfirmedEffect ||
    link.physicalRunId !== pending.issuerPhysicalRunId ||
    message?.role !== 'assistant' ||
    !message.toolCalls?.some(
      (call) => call.id === receipt.toolCallId && call.function.name === pending.toolName,
    )
  )
    return false
  return (
    approvalDecisionsForMessage(message, link, indexApprovalDecisions(decisions))?.decisions.get(
      receipt.toolCallId,
    ) === pending.decision
  )
}

function Announce({ choice, sentRef }: { choice: Pending; sentRef: RefObject<Pending | null> }) {
  const t = useTranslations('chat.approval')
  const navigation = useApprovalNavigation()
  useEffect(() => {
    if (navigation && sentRef.current !== choice) {
      sentRef.current = choice
      navigation.announce(t(choice.decision === 'approve' ? 'approved' : 'editApproved'))
    }
  }, [choice, navigation, sentRef, t])
  return null
}

export function useUnconfirmedWriteAnnouncement(
  session: AgUiChatSession,
  state: AgUiChatSessionState,
) {
  const [pending, setPending] = useState<Pending>()
  const sentRef = useRef<Pending | null>(null)
  const { snapshot: before, terminalSequence } = state
  const onUnconfirmedWrite = useCallback(
    (choice: SubmittedApproval) => {
      const after = session.getSnapshot()
      if (
        !before?.physicalInterruptRunId ||
        !after.terminalRunId ||
        after.terminalSequence !== terminalSequence + 1 ||
        after.recoveryError !== 'recovery_effect_unconfirmed'
      )
        return
      setPending({
        ...choice,
        threadId: before.threadId,
        policy: before.outputPolicyVersion,
        issuerPhysicalRunId: before.physicalInterruptRunId,
        failedPhysicalRunId: after.failedPhysicalRunId,
        runId: after.terminalRunId,
      })
    },
    [before, session, terminalSequence],
  )
  return {
    onUnconfirmedWrite,
    announcement:
      pending && recorded(state, pending) ? <Announce choice={pending} sentRef={sentRef} /> : null,
  }
}
