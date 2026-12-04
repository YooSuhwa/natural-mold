'use client'

import { useState } from 'react'
import Link from 'next/link'
import { useTranslations } from 'next-intl'
import { cn } from '@/lib/utils'
import { Popover, PopoverContent, PopoverTitle, PopoverTrigger } from '@/components/ui/popover'
import { useIsMobile } from '@/hooks/use-mobile'
import { BudgetSheet } from '@/components/usage/budget-sheet'
import { MemberBudget } from '@/components/usage/member-budget'
import { useMyUsageBudget } from '@/lib/hooks/use-my-usage'
import { formatContextWindow } from '@/lib/utils/provider'
import { formatCompactCount, formatDisplayNumber } from '@/lib/utils/display-format'
import type { TokenUsageBreakdown } from '@/lib/types'

interface ContextWindowGaugeProps {
  /** 가장 최근 assistant 턴 usage (점유량은 prompt_tokens). 첫 턴 전이면 null. */
  readonly usage: TokenUsageBreakdown | null
  /** 모델 컨텍스트 창 한도(토큰). null이면 비활성. */
  readonly contextWindow: number | null | undefined
  /** 게이지 옆에 함께 표시할 모델명. */
  readonly modelName?: string
}

// 14px ring. r=6 → circumference 2π·6 ≈ 37.699.
const RING_RADIUS = 6
const RING_CIRCUMFERENCE = 2 * Math.PI * RING_RADIUS

/** 사용자 지정: 80%↑ 경고색, 95%↑ 위험색. 그 미만은 중립. */
function levelColorClass(hasLimit: boolean, percent: number): string {
  if (!hasLimit) return 'text-muted-foreground/50'
  if (percent >= 95) return 'text-status-danger'
  if (percent >= 80) return 'text-status-warn'
  return 'text-muted-foreground'
}

export function ContextWindowGauge({ usage, contextWindow, modelName }: ContextWindowGaugeProps) {
  const [open, setOpen] = useState(false)
  const mobile = useIsMobile()
  const budget = useMyUsageBudget(open)
  const labels = useTranslations('usage.memberBudget')
  const t = useTranslations('chat.contextWindow')
  const hasLimit = typeof contextWindow === 'number' && contextWindow > 0
  const promptTokens = usage?.prompt_tokens ?? 0
  const percent = hasLimit ? Math.min((promptTokens / (contextWindow as number)) * 100, 100) : 0
  const roundedPercent = Math.round(percent)
  const colorClass = levelColorClass(hasLimit, percent)
  const strokeDashoffset = RING_CIRCUMFERENCE * (1 - percent / 100)

  const ring = (
    <span className={cn('inline-flex shrink-0 items-center gap-1.5', colorClass)}>
      <svg viewBox="0 0 16 16" className="size-3.5 -rotate-90" aria-hidden focusable="false">
        <circle
          cx="8"
          cy="8"
          r={RING_RADIUS}
          fill="none"
          strokeWidth={2.5}
          stroke="currentColor"
          className="text-border"
          {...(hasLimit ? {} : { strokeDasharray: '2 2' })}
        />
        {hasLimit ? (
          <circle
            cx="8"
            cy="8"
            r={RING_RADIUS}
            fill="none"
            strokeWidth={2.5}
            stroke="currentColor"
            strokeLinecap="round"
            strokeDasharray={RING_CIRCUMFERENCE}
            style={{ strokeDashoffset }}
          />
        ) : null}
      </svg>
      {hasLimit ? (
        <span className="tabular-nums">
          {formatCompactCount(promptTokens, { thousandSuffix: 'k' })} /{' '}
          {formatContextWindow(contextWindow)} · {roundedPercent}%
        </span>
      ) : (
        <span className="text-muted-foreground/50">{labels('unknownShort')}</span>
      )}
    </span>
  )

  const context = !hasLimit
    ? labels('unknownContext')
    : usage === null
      ? labels('beforeFirst')
      : labels('contextUsed', {
          used: formatDisplayNumber(promptTokens, { locale: 'en-US' }),
          limit: formatDisplayNumber(contextWindow, { locale: 'en-US' }),
          percent: roundedPercent,
        })
  const trigger = (
    <button
      type="button"
      aria-label={labels('open', { context })}
      className="flex max-w-full items-center gap-1.5 rounded-md px-1.5 py-0.5 moldy-ui-micro text-muted-foreground"
    >
      {modelName && (
        <span className="hidden max-w-40 truncate font-medium text-muted-foreground @md:block">
          {modelName}
        </span>
      )}
      {ring}
    </button>
  )
  const content = (detail: boolean) => (
    <>
      <div className="space-y-1 border-b pb-3">
        <p className="text-sm font-semibold">{t('label')}</p>
        <p className="text-sm tabular-nums">{context}</p>
        {hasLimit && percent >= 80 && (
          <p className={cn('text-xs', colorClass)}>{t('compactHint')}</p>
        )}
      </div>
      <MemberBudget query={budget} detail={detail} />
      {detail && (
        <Link
          className="block text-sm font-medium text-primary-strong"
          href="/settings/usage"
          onClick={() => setOpen(false)}
        >
          {labels('settings')}
        </Link>
      )}
    </>
  )
  if (mobile)
    return (
      <BudgetSheet trigger={trigger} open={open} onOpenChange={setOpen}>
        {content}
      </BudgetSheet>
    )
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger render={trigger} />
      <PopoverContent
        align="end"
        side="top"
        className="max-h-(--available-height) w-80 space-y-3 overflow-y-auto p-4"
      >
        <PopoverTitle className="font-heading text-base font-semibold">
          {labels('panelTitle')}
        </PopoverTitle>
        {content(true)}
      </PopoverContent>
    </Popover>
  )
}
