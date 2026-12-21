'use client'

import type { ComponentProps } from 'react'
import { SheetContent } from '@/components/ui/sheet'
import { cn } from '@/lib/utils'
import styles from './home.module.css'

export function HomeSheetContent({ className, ...props }: ComponentProps<typeof SheetContent>) {
  return (
    <SheetContent
      {...props}
      data-moldy-pilot="home"
      className={cn(styles.actionPanel, className)}
    />
  )
}
