'use client'

import { createContext, useContext } from 'react'
import type { Decision } from '@/lib/types'

export interface MultiApprovalContextValue {
  confirmed: (index: number) => boolean
  completed: boolean
  sending: boolean
  revision: (index: number) => number
  retryReason?: (index: number, id?: string | null) => string | undefined
  changeChoice: (index: number) => void
  setBlocked: (index: number, blocked: boolean) => void
  register: (actionIndex: number, approve: () => Promise<boolean>) => void
  unregister: (actionIndex: number) => void
  resolve: (actionIndex: number) => void
  submitDecision: (
    actionIndex: number,
    decision: Decision,
    displayText?: string,
    interruptId?: string | null,
    costExpiresAt?: string,
  ) => Promise<void>
  isActive: (actionIndex: number) => boolean
}

export const MultiApprovalContext = createContext<MultiApprovalContextValue | null>(null)

export function useMultiApproval(): MultiApprovalContextValue | null {
  return useContext(MultiApprovalContext)
}
