'use client'

import type { ComponentProps } from 'react'
import { useComposerViewport } from '@/components/chat/context/use-composer-viewport'
import { SheetContent } from '@/components/ui/sheet'
import { cn } from '@/lib/utils'
import styles from './home.module.css'

export function HomeSheetContent({
  className,
  ...props
}: Omit<ComponentProps<typeof SheetContent>, 'ref'>) {
  const setPanel = useComposerViewport()
  return (
    <SheetContent
      {...props}
      ref={setPanel}
      data-moldy-pilot="home"
      className={cn(styles.actionPanel, className)}
    />
  )
}
