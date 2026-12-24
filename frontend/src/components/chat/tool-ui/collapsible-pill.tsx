'use client'

import { useEffect, useRef, useState, type ReactNode } from 'react'
import {
  BrainIcon,
  ChevronDownIcon,
  CircleCheckIcon,
  CircleHelpIcon,
  CircleSlashIcon,
  Loader2Icon,
  UsersIcon,
  WrenchIcon,
  XCircleIcon,
  type LucideIcon,
} from 'lucide-react'
import { useTranslations } from 'next-intl'
import { cn } from '@/lib/utils'

export type PillStatus = 'loading' | 'success' | 'error' | 'cancelled' | 'unconfirmed'
export type PillKind = 'tool' | 'subagent' | 'thinking'

export function pillStatusFromAssistantUi(
  statusType:
    | 'running'
    | 'complete'
    | 'incomplete'
    | 'requires-action'
    | 'unconfirmed'
    | string
    | undefined,
): PillStatus {
  if (statusType === 'running' || statusType === 'requires-action') return 'loading'
  if (statusType === 'incomplete') return 'cancelled'
  if (statusType === 'unconfirmed') return 'unconfirmed'
  if (statusType === 'complete') return 'success'
  if (statusType === undefined) return 'loading'
  return 'error'
}

interface CollapsiblePillProps {
  status: PillStatus
  kind?: PillKind
  title: string
  meta?: ReactNode
  leadingIcon?: LucideIcon
  children?: ReactNode
  renderBody?: () => ReactNode
  defaultExpanded?: boolean
  onExpandedChange?: (expanded: boolean) => void
  trailing?: ReactNode
  onClick?: () => void
  className?: string
  titleClassName?: string
  wrapLabel?: boolean
}

const STATUS_META: Record<
  PillStatus,
  {
    Icon: LucideIcon
    iconClass: string
    containerClass: string
    spin?: boolean
  }
> = {
  loading: {
    Icon: Loader2Icon,
    iconClass: 'text-status-info',
    containerClass: '',
    spin: true,
  },
  success: {
    Icon: CircleCheckIcon,
    iconClass: 'text-status-success',
    containerClass: '',
  },
  error: {
    Icon: XCircleIcon,
    iconClass: 'text-status-danger',
    containerClass: 'border-status-danger/30 bg-status-danger/5',
  },
  unconfirmed: {
    Icon: CircleHelpIcon,
    iconClass: 'text-muted-foreground',
    containerClass: '',
  },
  cancelled: {
    Icon: CircleSlashIcon,
    iconClass: 'text-muted-foreground',
    containerClass: 'border-border/40 bg-muted/30',
  },
}

const KIND_ICON: Record<PillKind, LucideIcon> = {
  tool: WrenchIcon,
  subagent: UsersIcon,
  thinking: BrainIcon,
}

export function CollapsiblePill({
  status,
  kind,
  title,
  meta,
  leadingIcon,
  children,
  renderBody,
  defaultExpanded = false,
  onExpandedChange,
  trailing,
  onClick,
  className,
  titleClassName,
  wrapLabel = false,
}: CollapsiblePillProps) {
  const t = useTranslations('chat.toolDetails')
  const [expanded, setExpanded] = useState(defaultExpanded)
  const userToggledRef = useRef(false)
  const prevDefaultExpandedRef = useRef(defaultExpanded)
  useEffect(() => {
    if (defaultExpanded && !prevDefaultExpandedRef.current && !userToggledRef.current) {
      setExpanded(true)
    }
    prevDefaultExpandedRef.current = defaultExpanded
  }, [defaultExpanded])
  const toggleExpanded = () => {
    userToggledRef.current = true
    setExpanded((value) => !value)
    onExpandedChange?.(!expanded)
  }
  const { Icon: StatusIcon, iconClass, containerClass, spin } = STATUS_META[status]
  const HeaderIcon = leadingIcon ?? (kind ? KIND_ICON[kind] : null)
  const expandable =
    renderBody !== undefined || (children !== undefined && children !== null && children !== false)

  const headerInner = (
    <>
      <StatusIcon className={cn('size-3.5 shrink-0', iconClass, spin && 'animate-spin')} />
      {HeaderIcon ? (
        <HeaderIcon className="size-3 shrink-0 text-muted-foreground" aria-hidden />
      ) : null}
      {wrapLabel ? (
        <span className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-0.5 break-keep wrap-anywhere">
          <span className={cn('font-medium', titleClassName)}>{title}</span>
          {meta ? <span className="text-muted-foreground">{meta}</span> : null}
        </span>
      ) : (
        <>
          <span className={cn('truncate font-medium', titleClassName)}>{title}</span>
          {meta ? <span className="min-w-0 truncate text-muted-foreground">{meta}</span> : null}
        </>
      )}
    </>
  )

  if (!expandable && onClick) {
    if (trailing) {
      return (
        <div
          className={cn(
            'moldy-tool-pill group flex w-full items-center gap-2 px-3 py-2 text-left text-xs',
            containerClass,
            className,
          )}
        >
          <button
            type="button"
            onClick={onClick}
            className="flex min-w-0 flex-1 items-center gap-2 text-left"
          >
            {headerInner}
          </button>
          {trailing}
        </div>
      )
    }

    return (
      <button
        type="button"
        onClick={onClick}
        className={cn(
          'moldy-tool-pill group flex w-full items-center gap-2 px-3 py-2 text-left text-xs',
          containerClass,
          className,
        )}
      >
        {headerInner}
        {trailing}
      </button>
    )
  }

  return (
    <div className={cn('moldy-tool-pill w-full text-xs', containerClass, className)}>
      <div className="flex w-full items-center gap-2 px-3 py-2">
        <button
          type="button"
          className="flex min-w-0 flex-1 items-center gap-2 text-left"
          onClick={() => {
            if (expandable) toggleExpanded()
            else if (onClick) onClick()
          }}
          disabled={!expandable && !onClick}
        >
          {headerInner}
        </button>
        {trailing}
        {expandable ? (
          <button
            type="button"
            onClick={toggleExpanded}
            aria-label={t(expanded ? 'collapse' : 'expand')}
            aria-expanded={expanded}
            className="inline-flex size-6 shrink-0 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
          >
            <ChevronDownIcon
              className={cn('size-3.5 transition-transform duration-200', expanded && 'rotate-180')}
            />
          </button>
        ) : null}
      </div>
      {expandable && expanded ? (
        <div className="border-t px-3 py-2">{renderBody ? renderBody() : children}</div>
      ) : null}
    </div>
  )
}
