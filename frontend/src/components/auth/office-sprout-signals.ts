import { createContext } from 'react'

/** The login form only sends a screen position or the reveal toggle, never field content. */
export const OfficeSproutSignals = createContext<{
  lookAt: (clientX: number, clientY: number) => void
  cover: (revealed: boolean) => void
} | null>(null)
