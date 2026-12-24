'use client'

import { useId, type ReactNode } from 'react'
import { useTranslations } from 'next-intl'
import { Switch } from '@/components/ui/switch'
import type { Model } from '@/lib/types'

type Props = {
  readonly model?: Pick<Model, 'provider' | 'model_name' | 'supports_sampling'>
  readonly highReasoning: boolean
  readonly onHighReasoningChange: (enabled: boolean) => void
  readonly children: ReactNode
}

export function ModelSamplingSettings({
  model,
  highReasoning,
  onHighReasoningChange,
  children,
}: Props) {
  const t = useTranslations('agent.settings')
  const description = useId()
  if (model?.provider !== 'openai_compatible' || model.model_name !== 'claude-opus-5-5')
    return model?.supports_sampling === false ? null : children
  return (
    <div className="space-y-2">
      <label className="flex cursor-pointer items-center justify-between gap-3 text-sm font-medium">
        {t('highReasoning')}
        <Switch
          checked={highReasoning}
          onCheckedChange={onHighReasoningChange}
          aria-describedby={description}
        />
      </label>
      <p className="text-xs leading-relaxed text-muted-foreground" id={description}>
        {t('highReasoningDescription')}
      </p>
    </div>
  )
}
