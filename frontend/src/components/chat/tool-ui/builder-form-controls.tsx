'use client'

import { useRef, type ReactNode } from 'react'
import { useTranslations } from 'next-intl'
import { BuilderButton, BuilderFeedbackWrap, BuilderTextarea } from './builder-primitives'

interface BuilderFeedbackTextareaProps {
  value: string
  onChange: (v: string) => void
  disabled?: boolean
  placeholder?: string
  rows?: number
}

export function BuilderFeedbackTextarea({
  value,
  onChange,
  disabled = false,
  placeholder,
  rows = 2,
}: BuilderFeedbackTextareaProps) {
  const t = useTranslations('chat.builderApproval')
  const resolvedPlaceholder = placeholder ?? t('shortPlaceholder')
  const composingRef = useRef(false)
  return (
    <BuilderFeedbackWrap>
      <BuilderTextarea
        value={value}
        onChange={(e) => onChange(e.target.value)}
        onCompositionStart={() => {
          composingRef.current = true
        }}
        onCompositionEnd={() => {
          composingRef.current = false
        }}
        onKeyDown={(e) => {
          if (e.key === 'Enter' && composingRef.current) e.stopPropagation()
        }}
        placeholder={resolvedPlaceholder}
        rows={rows}
        disabled={disabled}
      />
    </BuilderFeedbackWrap>
  )
}

interface ActionButtonProps {
  onClick: () => void
  disabled?: boolean
  label: string
  icon?: ReactNode
}

export function MintActionButton({
  onClick,
  disabled,
  label,
  icon,
  describedBy,
}: ActionButtonProps & { describedBy?: string }) {
  return (
    <BuilderButton
      tone="primary"
      onClick={onClick}
      disabled={disabled}
      aria-describedby={describedBy}
      className="px-4"
    >
      {icon}
      {label}
    </BuilderButton>
  )
}

export function OutlineActionButton({
  onClick,
  disabled,
  label,
  icon,
  expanded,
}: ActionButtonProps & { expanded?: boolean }) {
  return (
    <BuilderButton tone="secondary" onClick={onClick} disabled={disabled} aria-expanded={expanded}>
      {icon}
      {label}
    </BuilderButton>
  )
}
