'use client'

import type { WorkflowAssistResponse } from '@/lib/types/workflow'
import { MoldyChat } from '@/components/chat/moldy-chat'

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

export function AiEditPanel({ proposal, ...options }: AiEditPanelProps) {
  return <MoldyChat preset="workflowEditor" {...options} hasProposal={proposal !== null} />
}
