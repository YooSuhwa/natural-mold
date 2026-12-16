'use client'

import { createContext, useContext, useLayoutEffect, useRef, useState, type ReactNode } from 'react'

import { cn } from '@/lib/utils'

const PopoverHostContext = createContext<HTMLElement | null>(null)

export function useComposerPopoverHost(): HTMLElement | null {
  return useContext(PopoverHostContext)
}

export function ComposerColumn({ children }: { readonly children: ReactNode }) {
  const column = useRef<HTMLDivElement>(null)
  const [overflowing, setOverflowing] = useState(false)
  const [popoverHost, setPopoverHost] = useState<HTMLDivElement | null>(null)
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
    <div className="mx-auto flex min-h-0 w-full max-w-3xl flex-col">
      <div
        ref={column}
        data-moldy-composer-column
        className={cn(
          'flex min-h-0 flex-col px-4 pb-4',
          overflowing && 'overflow-y-auto overscroll-contain',
        )}
      >
        <PopoverHostContext.Provider value={popoverHost}>{children}</PopoverHostContext.Provider>
      </div>
      <div ref={setPopoverHost} data-moldy-composer-popovers className="relative" />
    </div>
  )
}
