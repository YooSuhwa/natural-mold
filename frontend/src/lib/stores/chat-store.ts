import { atom } from 'jotai'
import type { TokenUsageBreakdown } from '@/lib/types'

export interface TokenUsage {
  inputTokens: number
  outputTokens: number
  cost: number
}

export const sessionTokenUsageAtom = atom<TokenUsage>({
  inputTokens: 0,
  outputTokens: 0,
  cost: 0,
})

export const latestTurnUsageAtom = atom<TokenUsageBreakdown | null>(null)

export type ReconnectState = 'idle' | 'reconnecting'

export const reconnectStateAtom = atom<ReconnectState>('idle')

export const chatCancelInFlightAtom = atom(false)

export interface PendingEditBranchPickerSuppression {
  conversationId: string | null
  messageId: string | null
  content: string
}

export const pendingEditBranchPickerSuppressionAtom =
  atom<PendingEditBranchPickerSuppression | null>(null)
