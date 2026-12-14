'use client'

import {
  createContext,
  useContext,
  useState,
  useLayoutEffect,
  type Dispatch,
  type SetStateAction,
  type ReactNode,
} from 'react'

// Keep only the page number across versions. A version still owns its bytes and renderer.
const PageContext = createContext<[number, Dispatch<SetStateAction<number>>] | null>(null)

type Bookmark = { documentKey: string; index: number }
const LastPage = createContext<[Bookmark | null, Dispatch<SetStateAction<Bookmark | null>>] | null>(
  null,
)

// The preview can temporarily unmount while a saved artifact is being fetched.
export function PreviewPageHost({ children }: { children: ReactNode }) {
  const last = useState<Bookmark | null>(null)
  return <LastPage.Provider value={last}>{children}</LastPage.Provider>
}

export function PreviewPageScope({
  documentKey,
  children,
}: {
  documentKey: string
  children: ReactNode
}) {
  const last = useContext(LastPage)
  const remember = last?.[1]
  const page = useState(() => (last?.[0]?.documentKey === documentKey ? last[0].index : 0))
  const [index] = page
  useLayoutEffect(() => {
    remember?.((prior) =>
      prior?.documentKey === documentKey && prior.index === index ? prior : { documentKey, index },
    )
  }, [documentKey, index, remember])
  return <PageContext.Provider value={page}>{children}</PageContext.Provider>
}

export function usePreviewPage() {
  const scoped = useContext(PageContext)
  const local = useState(0)
  return [...(scoped ?? local), scoped !== null] as const
}
