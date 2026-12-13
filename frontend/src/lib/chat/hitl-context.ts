'use client'

import { createContext, useContext } from 'react'
import type { Decision } from '@/lib/types'

export interface HiTLContextValue {
  onResumeDecisions: (decisions: Decision[], displayText?: string) => Promise<void>
  registerDecision?: (
    actionIndex: number,
    decision: Decision,
    displayText?: string,
    interruptId?: string | null,
  ) => Promise<void>
  canRespond?: boolean
  deadlineFor?: (interruptId?: string | null, actionIndex?: number) => string | null | undefined
  refreshPending?: () => void
  approvalGeneration?: string | null
  canRespondTo?: (interruptId?: string | null, actionIndex?: number) => boolean
  agentId?: string
}

export const HiTLContext = createContext<HiTLContextValue | null>(null)

export function useHiTL() {
  return useContext(HiTLContext)
}
