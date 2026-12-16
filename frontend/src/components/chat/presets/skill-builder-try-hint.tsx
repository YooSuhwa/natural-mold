'use client'

import { useAui } from '@assistant-ui/react'
import { CheckIcon } from 'lucide-react'
import { useTranslations } from 'next-intl'

export function SkillBuilderTryHint() {
  const t = useTranslations('skill.builderChat')
  const composer = useAui().composer

  return (
    <button
      type="button"
      data-testid="builder-try-hint"
      onClick={() => composer.setText(t('tryHintPrefill'))}
      className="mb-2 inline-flex items-center self-start gap-1.5 rounded-full border border-dashed border-border bg-background px-3 py-1.5 text-xs font-medium text-muted-foreground transition-colors hover:border-primary-strong hover:bg-primary/20 hover:text-primary-strong-text"
    >
      <CheckIcon className="size-3" />
      {t('tryHint')}
    </button>
  )
}
