'use client'

import { useTranslations } from 'next-intl'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { useModels } from '@/lib/hooks/use-models'
import type { Model } from '@/lib/types/model'

const endpoints: Record<string, string> = {
  openai: 'https://api.openai.com/v1',
  openrouter: 'https://openrouter.ai/api/v1',
}
function endpoint(model: Model) {
  return (model.base_url || endpoints[model.provider] || '').replace(/\/$/, '')
}

export function ImageModelPicker({
  value,
  onChange,
}: {
  value: Record<string, unknown>
  onChange: (next: Record<string, unknown>) => void
}) {
  const t = useTranslations('model.connection')
  const { data: models, isLoading, isError, refetch } = useModels()
  const choices =
    models?.filter(
      (m) =>
        m.is_visible &&
        m.output_modalities?.includes('image') &&
        ['openai', 'openrouter', 'openai_compatible'].includes(m.provider) &&
        endpoint(m).startsWith('https://'),
    ) ?? []
  const current = choices.find(
    (m) => m.model_name === value.image_model && endpoint(m) === value.base_url,
  )
  if (isError)
    return (
      <button type="button" className="text-sm underline" onClick={() => void refetch()}>
        {t('reload')}
      </button>
    )
  if (!choices.length)
    return <p className="text-xs text-muted-foreground">{t(isLoading ? 'loading' : 'empty')}</p>
  return (
    <Select
      value={current?.id ?? ''}
      onValueChange={(id) => {
        const model = choices.find((m) => m.id === id)
        if (model)
          onChange({
            ...value,
            base_url: endpoint(model),
            image_model: model.model_name,
            ...(value.base_url !== endpoint(model) ? { api_key: '' } : {}),
          })
      }}
    >
      <SelectTrigger className="w-full" aria-label={t('selectImage')}>
        <SelectValue placeholder={t('selectImage')}>
          {current ? `${current.display_name} · ${current.provider}` : t('selectImage')}
        </SelectValue>
      </SelectTrigger>
      <SelectContent>
        {choices.map((m) => (
          <SelectItem value={m.id} key={m.id}>
            {m.display_name} · {m.provider}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  )
}
