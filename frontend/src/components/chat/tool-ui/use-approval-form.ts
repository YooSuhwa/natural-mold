'use client'

import { useRef, useState } from 'react'
import { useTranslations } from 'next-intl'
import { toast } from 'sonner'
import { toApprove, toReject } from '@/lib/chat/decision-mappers'
import { useHiTL } from '@/lib/chat/hitl-context'
import { canRespondToAction } from '@/lib/chat/hitl-readiness'
import type { Decision } from '@/lib/types'

export type ApprovalDecision = 'approved' | 'revision' | null

export interface BuilderApprovalTarget {
  hitl_interrupt_id?: string
  hitl_action_index?: number
}

export interface UseApprovalFormOptions {
  /** revision 입력이 비어있을 때 사용할 메시지 */
  revisionFallback?: string
  /** 승인 시 디스플레이 텍스트 */
  approveDisplay?: string
  /** status.type 'complete' 여부 */
  isComplete: boolean
  target?: BuilderApprovalTarget
}

export interface ApprovalFormState {
  revision: string
  setRevision: (value: string) => void
  submitted: ApprovalDecision
  isRunning: boolean
  isLocked: boolean
  handleApprove: () => Promise<void>
  handleRevision: () => Promise<void>
}

/** 공통 approval 폼 — revision 텍스트, submitted 결정, HiTL resume 송신. */
export function useApprovalForm(options: UseApprovalFormOptions): ApprovalFormState {
  const t = useTranslations('chat.builderApproval')
  const approval = useTranslations('chat.approval')
  const {
    revisionFallback = t('requestRevision'),
    approveDisplay = t('approve'),
    isComplete,
    target,
  } = options

  const hitl = useHiTL()
  const [revision, setRevision] = useState('')
  const [submitted, setSubmitted] = useState<ApprovalDecision>(null)
  const submission = useRef(false)
  const isRunning = !isComplete
  const isLocked = !!submitted || !isRunning || !canRespondToAction(hitl, target)

  const submit = async (
    kind: Exclude<ApprovalDecision, null>,
    decision: Decision,
    text: string,
  ) => {
    if (!hitl || isLocked || submission.current) return
    const id = target?.hitl_interrupt_id
    const index = target?.hitl_action_index
    submission.current = true
    setSubmitted(kind)
    try {
      if (id && index !== undefined && hitl.registerDecision)
        await hitl.registerDecision(index, decision, text, id)
      else await hitl.onResumeDecisions([decision], text)
    } catch {
      submission.current = false
      setSubmitted(null)
      toast.error(approval('resumeFailed'))
    }
  }

  return {
    revision,
    setRevision,
    submitted,
    isRunning,
    isLocked,
    handleApprove: () => submit('approved', toApprove(), approveDisplay),
    handleRevision: () => {
      const message = revision.trim() || revisionFallback
      return submit('revision', toReject(message), message)
    },
  }
}
