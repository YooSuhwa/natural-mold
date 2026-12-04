'use client'

import { useId, useRef, useState, type ReactElement, type ReactNode } from 'react'
import { useTranslations } from 'next-intl'
import { Sheet, SheetContent, SheetTitle, SheetTrigger } from '@/components/ui/sheet'

interface Props {
  trigger: ReactElement
  open: boolean
  onOpenChange: (open: boolean) => void
  children: (expanded: boolean) => ReactNode
}

export function BudgetSheet({ trigger, open, onOpenChange, children }: Props) {
  const t = useTranslations('usage.memberBudget')
  const [expanded, setExpanded] = useState(false)
  const start = useRef<number | null>(null)
  const dragged = useRef(false)
  const contentId = useId()
  return (
    <Sheet
      open={open}
      onOpenChange={(next) => {
        if (!next) setExpanded(false)
        onOpenChange(next)
      }}
    >
      <SheetTrigger render={trigger} />
      <SheetContent side="bottom" className="max-h-dvh gap-2 overflow-hidden pb-6">
        <button
          type="button"
          className="mx-auto flex h-8 w-24 touch-none items-center justify-center"
          aria-label={t('resize')}
          aria-expanded={expanded}
          aria-controls={contentId}
          onPointerDown={(event) => {
            start.current = event.clientY
            dragged.current = false
            event.currentTarget.setPointerCapture(event.pointerId)
          }}
          onPointerCancel={() => {
            start.current = null
          }}
          onPointerUp={(event) => {
            if (start.current === null) return
            const delta = event.clientY - start.current
            start.current = null
            if (Math.abs(delta) >= 24) {
              dragged.current = true
              setExpanded(delta < 0)
            }
          }}
          onClick={() => {
            if (!dragged.current) setExpanded((v) => !v)
            dragged.current = false
          }}
          onKeyDown={(event) => {
            if (event.key === 'ArrowUp' || event.key === 'ArrowDown') {
              event.preventDefault()
              setExpanded(event.key === 'ArrowUp')
            }
          }}
        >
          <span aria-hidden className="h-1 w-10 rounded-full bg-muted-foreground/50" />
        </button>
        <SheetTitle className="px-4">{t('panelTitle')}</SheetTitle>
        <div id={contentId} className="space-y-4 overflow-y-auto overscroll-contain px-4">
          {children(expanded)}
        </div>
      </SheetContent>
    </Sheet>
  )
}
