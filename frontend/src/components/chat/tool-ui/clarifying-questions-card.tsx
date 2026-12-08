'use client'

import { useTranslations } from 'next-intl'

export interface ClarifyingQuestionsCardProps {
  /** 헤더 라벨. 기본 `확인이 필요해요`. */
  label?: string
  items: Array<string | { text: string; hint?: string }>
}

export function ClarifyingQuestionsCard({ label, items }: ClarifyingQuestionsCardProps) {
  const t = useTranslations('chat.intentSummary')
  const resolvedLabel = label ?? t('clarifyingTitle')
  return (
    <div className="moldy-chat-card px-4 py-3.5">
      <div className="mb-2 moldy-ui-compact font-semibold moldy-builder-color-muted">
        {resolvedLabel}
      </div>
      <ul className="m-0 list-disc pl-5 text-sm leading-relaxed moldy-builder-color-ink-2">
        {items.map((item, idx) => {
          const text = typeof item === 'string' ? item : item.text
          const hint = typeof item === 'string' ? undefined : item.hint
          return (
            <li key={idx}>
              {text}
              {hint && <span className="moldy-builder-color-muted-soft"> ({hint})</span>}
            </li>
          )
        })}
      </ul>
    </div>
  )
}
