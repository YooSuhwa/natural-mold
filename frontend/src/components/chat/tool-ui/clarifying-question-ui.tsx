'use client'

import { useCallback, useId, useMemo, useState } from 'react'
import { useAui, type ToolCallMessagePartProps } from '@assistant-ui/react'
import { MessageCircleQuestionIcon } from 'lucide-react'
import { useTranslations } from 'next-intl'
import { reportClientWarning } from '@/lib/logging/client-logger'
import { cn } from '@/lib/utils'
import { useApprovalDeadline } from '@/lib/hooks/use-approval-deadline'
import { CountdownBadge } from './countdown-badge'

const STATE_CLASS = {
  idle: 'cursor-pointer border-border hover:border-primary/50 hover:bg-accent',
  selected: 'border-primary bg-primary/10 text-primary-foreground ring-1 ring-primary/30',
  dimmed: 'cursor-default opacity-40',
} as const

interface ClarifyingArgs {
  question?: string
  option_1?: string
  option_2?: string
  option_3?: string
  /** 선택 만료 timeout (초) — 미지정 시 5분 */
  timeout_seconds?: number
  /** 식별자 — deadline 리셋 키로 사용 */
  approval_id?: string
}

interface ClarifyingResult {
  type: 'clarifying_question'
  question: string
  options: string[]
}

export function ClarifyingQuestionUI({
  args,
  result,
  status,
}: ToolCallMessagePartProps<ClarifyingArgs, string>) {
  const t = useTranslations('chat.clarifying')
  const aui = useAui()
  const [picked, setPicked] = useState<string | null>(null)
  const directInputLabel = t('directInput')

  const parsed = useMemo<ClarifyingResult | null>(() => {
    if (typeof result === 'string') {
      try {
        return JSON.parse(result) as ClarifyingResult
      } catch {
        return null
      }
    }
    return null
  }, [result])

  const question = parsed?.question ?? args?.question ?? ''
  const options =
    (Array.isArray(parsed?.options) ? parsed.options : undefined) ??
    ([args?.option_1, args?.option_2, args?.option_3, directInputLabel].filter(Boolean) as string[])

  const fallbackId = useId()
  const approvalId = args?.approval_id ?? `clarifying-${fallbackId}`

  // 만료는 시각적 신호만 — backend가 paused 상태가 아니므로 별도 resume 불필요
  const handleExpire = useCallback(() => {
    // no-op: remaining<=0이 picked===null과 함께 disabled 트리거
  }, [])

  const { remaining, isUrgent, formatted, extend } = useApprovalDeadline({
    approvalId,
    initialTimeoutSeconds: args?.timeout_seconds,
    onExpire: handleExpire,
    active: picked === null,
  })

  if (status.type === 'running' && !args?.question) {
    return null
  }

  const expired = remaining <= 0
  const disabled = picked !== null || expired

  const handleClick = (opt: string) => {
    if (disabled) return
    extend()
    setPicked(opt)
    if (opt === directInputLabel) {
      // 사용자가 직접 입력 — disabled 처리만, 입력창에 직접 타이핑
      return
    }
    try {
      aui.thread.append({
        content: [{ type: 'text', text: opt }],
      })
    } catch (err) {
      reportClientWarning('clarifying', 'thread append error:', err)
      setPicked(null)
    }
  }

  return (
    <div className="moldy-chat-card mt-2 p-4">
      <div className="mb-3 flex items-start gap-2">
        <MessageCircleQuestionIcon className="mt-0.5 size-4 shrink-0 text-primary-strong" />
        <p className="flex-1 text-sm font-medium">{question}</p>
        <CountdownBadge
          formatted={formatted}
          isUrgent={isUrgent}
          expired={expired}
          label={t('expiresIn')}
          expiredLabel={t('expired')}
        />
      </div>
      <div className="flex flex-wrap gap-2">
        {options.map((opt) => {
          const state: 'idle' | 'selected' | 'dimmed' = disabled
            ? picked === opt
              ? 'selected'
              : 'dimmed'
            : 'idle'
          return (
            <button
              key={opt}
              type="button"
              disabled={disabled}
              onClick={() => handleClick(opt)}
              className={cn(
                'rounded-full border px-3 py-1.5 text-xs transition-[background-color,border-color,color,box-shadow]',
                STATE_CLASS[state],
              )}
            >
              {opt}
            </button>
          )
        })}
      </div>
    </div>
  )
}
