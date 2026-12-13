'use client'
import buildStyle from '@/components/chat/builder.module.css'

import { CheckIcon } from 'lucide-react'
import { useTranslations } from 'next-intl'
import { BuilderBody, BuilderMuted, BuilderPill } from './builder-primitives'
import { PhaseCard, PhaseCardHeader } from './phase-card'

export type IntentConfidence = 'high' | 'medium' | 'low'

export interface IntentSummaryCardProps {
  name: string
  description: string
  tags?: string[]
  confidence?: IntentConfidence
  phaseLabel?: string
}

function IntentSummaryHeader({
  confidence = 'high',
  phaseLabel = 'Phase 2',
}: {
  confidence?: IntentConfidence
  phaseLabel?: string
}) {
  const t = useTranslations('chat.intentSummary')
  return (
    <PhaseCardHeader variant="gradient">
      <span className="inline-flex size-5 shrink-0 items-center justify-center rounded-full bg-[var(--builder-primary)] text-primary-strong-foreground">
        <CheckIcon className="size-2.5" strokeWidth={3.5} />
      </span>
      <span className={`text-xs font-semibold ${buildStyle.colorPrimaryInk}`}>{t('title')}</span>
      <BuilderMuted className="text-xs">· {phaseLabel}</BuilderMuted>
      <div className="flex-1" />
      <span className={`text-xs font-semibold uppercase tabular-nums ${buildStyle.colorMuted}`}>
        {t(`confidence.${confidence}`)}
      </span>
    </PhaseCardHeader>
  )
}

function IntentLabel({ text }: { text: string }) {
  return <div className={`mb-1 text-xs font-semibold ${buildStyle.colorMuted}`}>{text}</div>
}

export function IntentSummaryCard({
  name,
  description,
  tags,
  confidence = 'high',
  phaseLabel = 'Phase 2',
}: IntentSummaryCardProps) {
  const t = useTranslations('chat.intentSummary')
  return (
    <PhaseCard header={<IntentSummaryHeader confidence={confidence} phaseLabel={phaseLabel} />}>
      <BuilderBody loose>
        <IntentLabel text={t('agentName')} />
        <div className={`mb-3.5 text-lg font-bold ${buildStyle.colorInk}`}>{name}</div>

        <IntentLabel text={t('description')} />
        <p className={`mb-3.5 text-sm leading-relaxed ${buildStyle.colorInk2} [text-wrap:pretty]`}>
          {description}
        </p>

        {tags && tags.length > 0 && (
          <div className="flex flex-wrap gap-1.5">
            {tags.map((tag) => (
              <BuilderPill key={tag}>{tag}</BuilderPill>
            ))}
          </div>
        )}
      </BuilderBody>
    </PhaseCard>
  )
}
