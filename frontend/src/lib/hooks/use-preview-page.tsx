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

type Setting<T> = [T, Dispatch<SetStateAction<T>>]
type ViewSettings = { page: Setting<number>; zoom: Setting<number>; sheet: Setting<string | null> }
const PageContext = createContext<ViewSettings | null>(null)

type Bookmark = { documentKey: string; index: number; zoom: number; sheet: string | null }
const LastPage = createContext<[Bookmark | null, Dispatch<SetStateAction<Bookmark | null>>] | null>(
  null,
)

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
  const prior = last?.[0]?.documentKey === documentKey ? last[0] : null
  const page = useState(prior?.index ?? 0)
  const zoom = useState(prior?.zoom ?? 100)
  const sheet = useState(prior?.sheet ?? null)
  const [index] = page
  const [scale] = zoom
  const [name] = sheet
  useLayoutEffect(() => {
    remember?.((old) =>
      old?.documentKey === documentKey &&
      old.index === index &&
      old.zoom === scale &&
      old.sheet === name
        ? old
        : { documentKey, index, zoom: scale, sheet: name },
    )
  }, [documentKey, index, scale, name, remember])
  return <PageContext.Provider value={{ page, zoom, sheet }}>{children}</PageContext.Provider>
}

export function usePreviewPage() {
  const scoped = useContext(PageContext)
  const local = useState(0)
  return [...(scoped?.page ?? local), scoped !== null] as const
}

export function usePreviewZoom() {
  const scoped = useContext(PageContext)
  const local = useState(100)
  return scoped?.zoom ?? local
}

export function usePreviewSheet() {
  const scoped = useContext(PageContext)
  const local = useState<string | null>(null)
  return scoped?.sheet ?? local
}

export function useScopedPreview() {
  return useContext(PageContext) !== null
}
