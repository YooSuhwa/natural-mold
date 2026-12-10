'use client'

import type { ReactNode } from 'react'
import { cn } from '@/lib/utils'

interface PhaseCardProps {
  header: ReactNode
  children: ReactNode
  footer?: ReactNode
  className?: string
}

export function PhaseCard({ header, children, footer, className }: PhaseCardProps) {
  return (
    <div className={cn('moldy-phase-card', className)}>
      {header}
      <div>{children}</div>
      {footer}
    </div>
  )
}

interface PhaseCardHeaderProps {
  children: ReactNode
  variant?: 'gradient' | 'plain'
  className?: string
}

export function PhaseCardHeader({ children, variant = 'plain', className }: PhaseCardHeaderProps) {
  return (
    <div className={cn('moldy-phase-card-header', className)} data-variant={variant}>
      {children}
    </div>
  )
}

interface PhaseCardFooterProps {
  children: ReactNode
  className?: string
}

export function PhaseCardFooter({ children, className }: PhaseCardFooterProps) {
  return <div className={cn('moldy-phase-card-footer', className)}>{children}</div>
}
