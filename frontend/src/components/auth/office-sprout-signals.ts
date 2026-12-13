import { createContext } from 'react'

export const OfficeSproutSignals = createContext<{
  lookAt: (clientX: number, clientY: number) => void
  cover: (revealed: boolean) => void
  failed: () => void
} | null>(null)
