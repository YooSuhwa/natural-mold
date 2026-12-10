import { useTranslations } from 'next-intl'
import type { RoomFollowupStatus } from './room-cards-followup'
import type { RoomReplyPlan } from './room-composer-routing'

export interface RoomReplyAcknowledgement {
  assignmentId: string
  clientRequestId: string
  status: RoomFollowupStatus
}

export function RoomReplyHint({ plan, newWork }: { plan: RoomReplyPlan; newWork: boolean }) {
  const t = useTranslations('roomComposer')
  const text =
    plan.kind === 'clarify'
      ? t(plan.reason === 'conflict' ? 'replyConflict' : 'replyAmbiguous')
      : plan.kind === 'followup'
        ? t(plan.assignment.status === 'completed' ? 'replyRevision' : 'replySupplement', {
            attempt: plan.assignment.attemptNo,
          })
        : t(newWork ? 'replyNewWork' : 'replyRecord')
  return (
    <span role="status" data-room-reply-mode={plan.kind} className="text-xs text-muted-foreground">
      {text}
    </span>
  )
}

export function RoomReplyReceipt({ receipt }: { receipt: RoomReplyAcknowledgement }) {
  const t = useTranslations('roomTimeline.assignments.followup')
  return (
    <p
      role="status"
      className="text-sm text-muted-foreground"
      data-room-followup-status={receipt.status}
      data-room-followup-assignment-id={receipt.assignmentId}
      data-room-followup-client-request-id={receipt.clientRequestId}
    >
      {t(receipt.status)}
    </p>
  )
}
