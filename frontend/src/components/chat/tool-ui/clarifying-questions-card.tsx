'use client'
import buildStyle from '@/components/chat/builder.module.css'

import { useTranslations } from 'next-intl'

export interface ClarifyingQuestionsCardProps {
  label?: string
  items: Array<string | { text: string; hint?: string }>
}

export function ClarifyingQuestionsCard({ label, items }: ClarifyingQuestionsCardProps) {
  const t = useTranslations('chat.intentSummary')
  const resolvedLabel = label ?? t('clarifyingTitle')
  return (
    <div className="moldy-chat-card px-4 py-3.5">
      <div className={`mb-2 text-xs font-semibold ${buildStyle.colorMuted}`}>{resolvedLabel}</div>
      <ul className={`m-0 list-disc pl-5 text-sm leading-relaxed ${buildStyle.colorInk2}`}>
        {items.map((item, idx) => {
          const text = typeof item === 'string' ? item : item.text
          const hint = typeof item === 'string' ? undefined : item.hint
          return (
            <li key={idx}>
              {text}
              {hint && <span className={buildStyle.colorMutedSoft}> ({hint})</span>}
            </li>
          )
        })}
      </ul>
    </div>
  )
}
