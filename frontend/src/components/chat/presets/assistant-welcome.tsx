'use client'

import { useAui } from '@assistant-ui/react'
import { useTranslations } from 'next-intl'
import { FixHero } from '@/components/agent/fix-hero'

export const assistantImage = '/agent-fix-hero.webp'
export const creationImage = '/agent-create-hero.webp'

export function AssistantWelcome({
  agentName,
  createMode = false,
}: {
  agentName?: string
  createMode?: boolean
}) {
  const t = useTranslations('agent.assistant')
  const ts = useTranslations('agent.suggestion')
  const heroImage = createMode ? creationImage : assistantImage
  const heroTitle =
    createMode || !agentName ? t('fixHeroTitleNew') : t('fixHeroTitle', { agentName })
  const composer = useAui().optional.composer

  return (
    <div className="flex h-full flex-col items-center justify-center-safe overflow-y-auto px-2 text-center">
      <FixHero
        imageSrc={heroImage}
        title={heroTitle}
        subtitle={t('fixHeroSubtitle')}
        suggestions={[ts('addTavily'), ts('addTodo'), ts('compactPrompt')]}
        onSuggestionClick={(s) => composer?.setText(s)}
      />
    </div>
  )
}
