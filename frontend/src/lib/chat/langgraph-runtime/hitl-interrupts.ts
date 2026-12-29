import type { ActionRequest, Decision, StandardInterruptPayload, ToolCallInfo } from '@/lib/types'
import { privateReview } from '@/lib/display/tool-labels'
import { standardInterruptToToolCalls } from '@/lib/chat/standard-interrupt'

export interface ApprovalResult {
  decision: 'approved' | 'modified' | 'rejected'
  modified_args?: Record<string, unknown>
  reason?: string
}

export interface ResolvedInterruptToolCall {
  readonly toolCall: ToolCallInfo
  readonly result: ApprovalResult
  readonly userMessageId?: string
  readonly action?: ActionRequest
}

function resultFromDecision(decision: Decision, actionName?: string): ApprovalResult {
  switch (decision.type) {
    case 'approve':
      return { decision: 'approved' }
    case 'edit':
      return decision.edited_action && !privateReview(actionName)
        ? { decision: 'modified', modified_args: decision.edited_action.args }
        : { decision: 'modified' }
    case 'reject':
      return decision.message
        ? { decision: 'rejected', reason: decision.message }
        : { decision: 'rejected' }
    case 'respond':
      return { decision: 'approved' }
  }
}

export function resolvedInterruptToolCallsFromDecisions(
  payload: StandardInterruptPayload,
  decisions: readonly Decision[],
): ResolvedInterruptToolCall[] {
  const toolCalls = standardInterruptToToolCalls(payload)
  return decisions.flatMap((decision, index) => {
    const toolCall = toolCalls[index]
    if (!toolCall) return []
    return [
      {
        toolCall,
        result: resultFromDecision(decision, payload.action_requests[index]?.name),
        action: payload.action_requests[index],
      },
    ]
  })
}
