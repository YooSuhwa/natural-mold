'use client'

import { useId, type ReactNode } from 'react'
import { useTranslations } from 'next-intl'
import { Switch } from '@/components/ui/switch'
import type { Model } from '@/lib/types'

type SamplingModel = Pick<
  Model,
  'provider' | 'model_name' | 'supports_temperature' | 'supports_top_p'
>

type Props = {
  readonly model?: SamplingModel
  readonly fallbacks?: readonly (SamplingModel | undefined)[]
  readonly highReasoning: boolean
  readonly onHighReasoningChange: (enabled: boolean) => void
  readonly temperature: ReactNode
  readonly topP: ReactNode
}

export function ModelSamplingSettings({
  model,
  fallbacks = [],
  highReasoning,
  onHighReasoningChange,
  temperature,
  topP,
}: Props) {
  const t = useTranslations('agent.settings')
  const description = useId()

  function offered(supports: 'supports_temperature' | 'supports_top_p', control: ReactNode) {
    if (model?.[supports] !== false) return control
    if (fallbacks.every((fallback) => fallback?.[supports] === false)) return null
    return (
      <div className="space-y-1.5">
        {control}
        <p className="text-xs leading-relaxed text-muted-foreground">{t('fallbackOnlyValue')}</p>
      </div>
    )
  }

  return (
    <>
      {model?.provider === 'openai_compatible' && model.model_name === 'claude-opus-5-5' ? (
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
      ) : null}
      {offered('supports_temperature', temperature)}
      {offered('supports_top_p', topP)}
    </>
  )
}
