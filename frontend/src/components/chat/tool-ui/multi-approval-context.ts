'use client'

import { createContext, useContext } from 'react'
import type { Decision } from '@/lib/types'

export interface MultiApprovalContextValue {
  register: (actionIndex: number, approve: () => Promise<boolean>) => void
  unregister: (actionIndex: number) => void
  resolve: (actionIndex: number) => void
  submitDecision: (
    actionIndex: number,
    decision: Decision,
    displayText?: string,
    interruptId?: string | null,
  ) => Promise<void>
  isActive: (actionIndex: number) => boolean
}

export const MultiApprovalContext = createContext<MultiApprovalContextValue | null>(null)

export function useMultiApproval(): MultiApprovalContextValue | null {
  return useContext(MultiApprovalContext)
}
