'use client'

import { createContext, useContext, type ReactNode } from 'react'

const ToolGroupChildContext = createContext(false)

export function ToolGroupChildProvider({ children }: { children: ReactNode }) {
  return <ToolGroupChildContext.Provider value={true}>{children}</ToolGroupChildContext.Provider>
}

export function useIsToolGroupChild(): boolean {
  return useContext(ToolGroupChildContext)
}
