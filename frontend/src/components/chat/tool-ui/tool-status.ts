'use client'

import { createContext, useContext } from 'react'

export const ToolRunActive = createContext(false)

export function toolResultMissing(statusType: string | undefined, result: unknown): boolean {
  return statusType === 'complete' && result === undefined
}

export function useToolStatusType<T extends string | undefined>(
  statusType: T,
  result: unknown,
): T | 'running' | 'unconfirmed' {
  const active = useContext(ToolRunActive)
  if (!toolResultMissing(statusType, result)) return statusType
  return active ? 'running' : 'unconfirmed'
}
