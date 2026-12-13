'use client'

import { createContext, useContext } from 'react'

export const DesignScope = createContext<string | undefined>(undefined)
export function useDesignScope() {
  return useContext(DesignScope)
}
