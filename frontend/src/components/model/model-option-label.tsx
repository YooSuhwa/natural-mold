'use client'

import { useTranslations } from 'next-intl'

import type { Model } from '@/lib/types/model'

export function ModelOptionLabel({
  model,
  ownerOnly = false,
}: {
  readonly model: Pick<Model, 'display_name' | 'provider'>
  readonly ownerOnly?: boolean
}) {
  const t = useTranslations('model.select')
  return (
    <span className="flex flex-col">
      <span className="flex items-center gap-2">
        <span>{model.display_name}</span>
        <span className="text-xs text-muted-foreground">{model.provider}</span>
      </span>
      {ownerOnly ? <span className="text-xs text-muted-foreground">{t('ownerOnly')}</span> : null}
    </span>
  )
}
