import type { RoomTimelineAssignment, RoomTimelineMessage } from '@/lib/ag-ui/room-types'
import type { RoomFollowupAction, RoomFollowupStatus } from './room-cards-followup'
import type { RoomPostDraft } from './room-composer-types'

export type RoomReplyRouting =
  | { kind: 'attempt'; assignment: RoomTimelineAssignment }
  | { kind: 'ambiguous' }
  | { kind: 'record' }

export type RoomReplyPlan =
  | { kind: 'post' }
  | { kind: 'clarify'; reason: 'ambiguous' | 'conflict' }
  | { kind: 'followup'; assignment: RoomTimelineAssignment }

/** A result's explicit binding and the viewer's projected right identify the target attempt. */
export function roomReplyRouting(
  source: RoomTimelineMessage,
  assignments: readonly RoomTimelineAssignment[],
): RoomReplyRouting | undefined {
  if (source.author.kind !== 'agent' || (source.state !== 'posted' && source.state !== 'edited'))
    return undefined
  if (source.assignmentId) {
    const assignment = assignments.find((entry) => entry.id === source.assignmentId)
    return assignment?.canFollowup ? { kind: 'attempt', assignment } : { kind: 'record' }
  }
  const possible = assignments.filter(
    (entry) => entry.messageId === source.threadId && entry.canFollowup,
  )
  return possible.length > 1 ? { kind: 'ambiguous' } : { kind: 'record' }
}

export function planRoomReply(
  draft: Omit<RoomPostDraft, 'clientRequestId'>,
  route?: RoomReplyRouting,
): RoomReplyPlan {
  if (draft.audience === 'humans' || !draft.replyToMessageId || !route || route.kind === 'record')
    return { kind: 'post' }
  if (route.kind === 'ambiguous') return { kind: 'clarify', reason: 'ambiguous' }
  if (draft.recipientIds.length || draft.fileVersionIds.length || draft.resultFileFormat)
    return { kind: 'clarify', reason: 'conflict' }
  return { kind: 'followup', assignment: route.assignment }
}

/** Dispatch the intent frozen for this UUID, including when an accepted receipt was lost. */
export async function dispatchRoomReply(
  draft: RoomPostDraft,
  plan: RoomReplyPlan,
  onPost: (draft: RoomPostDraft) => Promise<void>,
  onFollowup?: RoomFollowupAction,
): Promise<RoomFollowupStatus | undefined> {
  if (plan.kind === 'post') {
    await onPost(draft)
    return undefined
  }
  if (plan.kind === 'followup' && onFollowup) {
    return onFollowup(plan.assignment, draft.text, draft.clientRequestId)
  }
  throw new Error('The selected room reply cannot be dispatched')
}
