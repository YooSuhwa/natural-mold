'use client'

import type { WorkflowAssistResponse } from '@/lib/types/workflow'
import { MoldyChat } from '@/components/chat/moldy-chat'

/** The proposal the editor holds: plan first for a large change, then the canvas diff. */
export interface PendingProposal {
  response: WorkflowAssistResponse
  reviewing: boolean
}

export interface AiEditPanelProps {
  workflowId: string
  revision: number
  authorized: boolean
  canSend: boolean
  proposal: PendingProposal | null
  onProposal: (response: WorkflowAssistResponse) => void
  onReview: () => void
}

/**
 * The editor's "AI" tab (workflow-plan 3.7, W5): the person asks, the model asks back or
 * proposes a change. A proposal is never saved here; the editor shows it as a diff and the
 * person applies or discards all of it.
 */
export function AiEditPanel({ proposal, ...options }: AiEditPanelProps) {
  return <MoldyChat preset="workflowEditor" {...options} hasProposal={proposal !== null} />
}
