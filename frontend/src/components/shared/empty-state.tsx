import type { ReactNode } from 'react'
import { EmptyStateIcon, type DomainIconId } from '@/components/shared/icon'
import { cn } from '@/lib/utils'

export interface EmptyStateProps {
  kind?: 'first-use' | 'no-results' | 'forbidden'
  icon?: ReactNode
  iconId?: string | null
  iconFallback?: DomainIconId
  title: string
  description?: string
  action?: ReactNode
  className?: string
}

export function EmptyState({
  kind,
  icon,
  iconId,
  iconFallback,
  title,
  description,
  action,
  className,
}: EmptyStateProps) {
  return (
    <div data-empty-kind={kind} className={cn('moldy-empty-state', className)}>
      {icon ? (
        <div className="moldy-empty-state-icon">{icon}</div>
      ) : iconId ? (
        <EmptyStateIcon iconId={iconId} fallback={iconFallback} />
      ) : null}
      <div className="min-w-0 space-y-1 break-keep text-pretty">
        <p className="text-sm font-semibold text-foreground">{title}</p>
        {description && <p className="text-sm leading-6 text-muted-foreground">{description}</p>}
      </div>
      {action}
    </div>
  )
}
