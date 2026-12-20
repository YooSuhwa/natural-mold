'use client'

import { useEffect, useRef, useState, type MouseEvent, type RefObject } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { currentOrgScope } from '@/lib/org-scope/org-scope-signal'
import { moldyQueryKeys } from '@/lib/query-keys/moldy'

export type SearchPosition = {
  query: string
  target: string
  pages: number
  top: number
}

type Visit = SearchPosition & { ticket: string }

export function useSearchReturn(orgId: string, owner: string, scope: string) {
  const cache = useQueryClient()
  const key = moldyQueryKeys.searchReturn(orgId, owner, scope, currentOrgScope().generation)
  const [position, change] = useState(() => {
    if (typeof window === 'undefined') return
    const saved = cache.getQueryData<Visit>(key)
    if (saved && window.history.state?.moldySearch === saved.ticket) return saved
  })
  useEffect(() => {
    if (position && cache.getQueryData<Visit>(key)?.ticket === position.ticket) {
      cache.removeQueries({ queryKey: key, exact: true })
    }
  }, [cache, key, position])
  function save(event: MouseEvent<HTMLAnchorElement>, query: string, pages: number) {
    if (
      event.defaultPrevented ||
      event.button !== 0 ||
      event.metaKey ||
      event.ctrlKey ||
      event.altKey ||
      event.shiftKey
    )
      return
    const link = event.currentTarget
    const target = link.dataset.result
    if (!target) return
    const ticket = crypto.randomUUID()
    const top = scrollArea(link)?.scrollTop ?? 0
    try {
      window.history.replaceState({ ...window.history.state, moldySearch: ticket }, '')
      cache.setQueryData<Visit>(key, { ticket, query, top, pages, target })
    } catch {
      cache.removeQueries({ queryKey: key, exact: true })
    }
  }
  return { position, save, reset: () => change(undefined) }
}

export function scrollArea(element: HTMLElement) {
  return element.closest<HTMLElement>('[data-slot="sheet-content"]')
}

export function useResultFocus(
  position: SearchPosition | undefined,
  container: RefObject<HTMLElement | null>,
  query: string,
  result: {
    data?: { pages: unknown[] }
    isSuccess: boolean
    isFetching: boolean
    hasNextPage: boolean
    fetchNextPage: () => Promise<unknown>
  },
) {
  const handled = useRef<SearchPosition | null>(null)
  const { isSuccess, isFetching, hasNextPage, fetchNextPage } = result
  const pages = result.data?.pages.length ?? 0
  useEffect(() => {
    if (
      !position ||
      position === handled.current ||
      query !== position.query ||
      !isSuccess ||
      isFetching
    )
      return
    const root = container.current
    if (!root) return
    const selected = Array.from(root.querySelectorAll<HTMLElement>('[data-result]')).find(
      (item) => item.dataset.result === position.target,
    )
    if (!selected && hasNextPage && pages < position.pages) {
      void fetchNextPage()
      return
    }
    const frame = window.requestAnimationFrame(() => {
      if (!root.isConnected) return
      handled.current = position
      const area = scrollArea(root)
      if (!selected) {
        root.querySelector('input')?.focus()
        if (area) area.scrollTop = 0
        return
      }
      selected.focus({ preventScroll: true })
      if (area) {
        area.scrollTop = position.top
        const box = selected.getBoundingClientRect()
        const viewport = area.getBoundingClientRect()
        if (box.top < viewport.top || box.bottom > viewport.bottom)
          selected.scrollIntoView({ block: 'nearest' })
      }
    })
    return () => window.cancelAnimationFrame(frame)
  }, [container, fetchNextPage, hasNextPage, isFetching, isSuccess, pages, position, query])
}
