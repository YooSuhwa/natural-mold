'use client'

import {
  createContext,
  useContext,
  useState,
  type Dispatch,
  type SetStateAction,
  type ReactNode,
} from 'react'

// Keep only the page number across versions. A version still owns its bytes and renderer.
const PageContext = createContext<[number, Dispatch<SetStateAction<number>>] | null>(null)

export function PreviewPageScope({ children }: { children: ReactNode }) {
  const page = useState(0)
  return <PageContext.Provider value={page}>{children}</PageContext.Provider>
}

export function usePreviewPage() {
  const scoped = useContext(PageContext)
  const local = useState(0)
  return scoped ?? local
}
