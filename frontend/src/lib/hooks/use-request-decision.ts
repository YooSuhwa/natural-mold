'use client'

import { useRef, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { approvalQueryKeys } from '@/lib/query-keys/approvals'
import type { ApprovalView, InboxDecision } from '@/lib/types/approval'
import { useDecideApproval } from './use-approvals'
import { useApprovalDeadline, parseDeadline } from './use-approval-deadline'

// Mount per request version. Only the server can settle or expire a request.
export function useRequestDecision(request: ApprovalView, checkingAccess = false) {
  const client = useQueryClient()
  const decision = useDecideApproval()
  const sent = useRef(false)
  const [accepted, setAccepted] = useState(false)
  const [reason, setReason] = useState('')
  const waiting = request.status === 'pending' && !accepted
  const clock = useApprovalDeadline({
    approvalId: request.id,
    expiresAt: request.expires_at ?? null,
    active: waiting && !checkingAccess,
    onExpire: () => void client.invalidateQueries({ queryKey: approvalQueryKeys.all }),
  })
  const pending = waiting && !checkingAccess && !clock.expired
  const canChoose = (type: InboxDecision['type']) =>
    pending && request.actions.length === 1 && request.actions[0].allowed_decisions.includes(type)
  function submit(
    decisions: InboxDecision[],
    options: { onError: (error: unknown) => void; onSuccess?: () => void },
  ) {
    if (
      !pending ||
      sent.current ||
      decision.isPending ||
      !request.id ||
      !decisions.length ||
      decisions.length !== request.actions.length ||
      !(parseDeadline(request.expires_at) > Date.now()) ||
      decisions.some(({ type }, i) => !request.actions[i].allowed_decisions.includes(type))
    )
      return
    sent.current = true
    decision.mutate(
      { id: request.id, decisions },
      {
        onSuccess: () => {
          setReason('')
          setAccepted(true)
          options.onSuccess?.()
        },
        // useDecideApproval waits for a server refetch before allowing another attempt.
        onError: (error) => {
          sent.current = false
          const choice = decisions.length === 1 ? decisions[0] : undefined
          if (choice?.type === 'reject') setReason(choice.message ?? '')
          options.onError(error)
        },
      },
    )
  }
  return {
    ...clock,
    pending,
    canChoose,
    rejectionReason: { value: reason, onChange: setReason },
    submit,
    isPending: decision.isPending,
    unconfirmed: decision.isError,
  }
}
