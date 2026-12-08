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
  /** 'gradient' = mint gradient (IntentSummary), 'plain' = bottom border only (ToolRecommendation). */
  variant?: 'gradient' | 'plain'
  className?: string
}

/**
 * 카드 헤더 스트립.
 *
 * - gradient: 민트 그라데이션 + bottom border (Phase 완료 결과 카드 — 의도 수집 완료 등)
 * - plain: white + bottom border (review/approval 카드 — 도구 추천 등)
 */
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
