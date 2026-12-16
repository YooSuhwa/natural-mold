'use client'

import { useLayoutEffect, useRef, useState, type ReactNode } from 'react'

import { cn } from '@/lib/utils'

const FLOOR_REM = 7

export function ConnectionCardsArea({ children }: { readonly children: ReactNode }) {
  const content = useRef<HTMLDivElement>(null)
  const [tall, setTall] = useState(false)
  useLayoutEffect(() => {
    const element = content.current
    if (!element) return
    const measure = () => {
      const rem = parseFloat(getComputedStyle(document.documentElement).fontSize) || 16
      setTall(element.getBoundingClientRect().height > FLOOR_REM * rem)
    }
    measure()
    const observer = new ResizeObserver(measure)
    observer.observe(element)
    return () => observer.disconnect()
  }, [])
  return (
    <div
      data-moldy-connection-cards
      className={cn('max-h-72 overflow-y-auto', tall ? 'min-h-28' : 'shrink-0')}
    >
      <div ref={content}>{children}</div>
    </div>
  )
}
