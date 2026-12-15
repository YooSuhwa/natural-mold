'use client'

import {
  createContext,
  createRef,
  useRef,
  type RefObject,
  useCallback,
  useContext,
  useState,
  useLayoutEffect,
  type Dispatch,
  type SetStateAction,
  type ReactNode,
} from 'react'

type Setting<T> = [T, Dispatch<SetStateAction<T>>]
type PageAnchor = { page: number; fraction: number }
type Positions = {
  areas: Map<string, { top: number; left: number }>
  anchor: RefObject<PageAnchor | null>
}
type ViewSettings = {
  positions: Positions
  page: Setting<number>
  zoom: Setting<number>
  sheet: Setting<string | null>
}
const PageContext = createContext<ViewSettings | null>(null)

type Bookmark = {
  positions: Positions
  documentKey: string
  index: number
  zoom: number
  sheet: string | null
}
const LastPage = createContext<[Bookmark | null, Dispatch<SetStateAction<Bookmark | null>>] | null>(
  null,
)

export function PreviewPageHost({ children }: { children: ReactNode }) {
  const parent = useContext(LastPage)
  const last = useState<Bookmark | null>(null)
  if (parent) return children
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
  const [positions] = useState<Positions>(
    () => prior?.positions ?? { areas: new Map(), anchor: createRef<PageAnchor>() },
  )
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
        : { documentKey, index, zoom: scale, sheet: name, positions },
    )
  }, [documentKey, index, scale, name, remember, positions])
  return (
    <PageContext.Provider value={{ page, zoom, sheet, positions }}>{children}</PageContext.Provider>
  )
}

export function usePreviewPageAnchor() {
  const anchor = useContext(PageContext)?.positions.anchor
  const local = useRef<PageAnchor | null>(null)
  return anchor ?? local
}

export function usePreviewScroll() {
  const positions = useContext(PageContext)?.positions.areas
  return useCallback(
    (body: HTMLDivElement | null) => {
      if (!body || !positions) return
      const areas = {
        rail: body.closest<HTMLElement>('[data-slot="chat-right-rail-scroll"]'),
        surface: body.parentElement,
        sheet: body.querySelector<HTMLElement>('[data-slot="sheet-scroll"]'),
      }
      const release: (() => void)[] = []
      for (const [name, area] of Object.entries(areas)) {
        if (!area) continue
        const previous = positions.get(name)
        if (previous) {
          area.scrollTop = previous.top
          area.scrollLeft = previous.left
        }
        const record = () => {
          positions.set(name, { top: area.scrollTop, left: area.scrollLeft })
        }
        area.addEventListener('scroll', record)
        release.push(() => area.removeEventListener('scroll', record))
      }
      return () => {
        for (const remove of release) remove()
      }
    },
    [positions],
  )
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
