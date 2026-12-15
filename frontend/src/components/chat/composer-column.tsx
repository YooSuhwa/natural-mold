'use client'

import { useLayoutEffect, useRef, useState, type ReactNode } from 'react'

import { cn } from '@/lib/utils'

export function ComposerColumn({ children }: { readonly children: ReactNode }) {
  const column = useRef<HTMLDivElement>(null)
  const [overflowing, setOverflowing] = useState(false)
  useLayoutEffect(() => {
    const element = column.current
    if (!element) return
    const measure = () => setOverflowing(element.scrollHeight > element.clientHeight + 1)
    const resize = new ResizeObserver(measure)
    const watch = () => {
      resize.disconnect()
      resize.observe(element)
      for (const child of element.children) resize.observe(child)
      measure()
    }
    const mutations = new MutationObserver(watch)
    mutations.observe(element, { childList: true })
    watch()
    return () => {
      mutations.disconnect()
      resize.disconnect()
    }
  }, [])
  return (
    <div
      ref={column}
      data-moldy-composer-column
      className={cn(
        'mx-auto flex min-h-0 w-full max-w-3xl flex-col px-4 pb-4',
        overflowing && 'overflow-y-auto overscroll-contain',
      )}
    >
      {children}
    </div>
  )
}
