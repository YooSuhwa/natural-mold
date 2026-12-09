'use client'

import { useTranslations } from 'next-intl'

import { cn } from '@/lib/utils'
import type { ModelSource } from '@/lib/types/model'

interface ModelSourceBadgeProps {
  source: ModelSource | null | undefined
  className?: string
}

const CATALOG_CLASSES = 'moldy-status-surface moldy-status-info'
const MANUAL_CLASSES = 'bg-muted text-muted-foreground ring-border'

const SOURCE_LABEL_KEY: Record<string, string> = {
  openrouter: 'source.openrouter',
  litellm: 'source.litellm',
  manual: 'source.manual',
}

export function ModelSourceBadge({ source, className }: ModelSourceBadgeProps) {
  const t = useTranslations('model.sourceBadge')
  if (!source) {
    return (
      <span
        className={cn(
          'inline-flex items-center rounded-full bg-muted px-2 py-0.5 text-xs font-medium text-muted-foreground ring-1 ring-inset ring-border',
          className,
        )}
      >
        —
      </span>
    )
  }

  const isManual = source === 'manual'
  const sourceKey = SOURCE_LABEL_KEY[source]
  const label = isManual ? t('manual') : t('catalog')
  const tooltip = isManual
    ? t('manualTooltip')
    : t('catalogTooltip', { source: sourceKey ? t(sourceKey) : source })

  return (
    <span
      data-source={source}
      title={tooltip}
      className={cn(
        'inline-flex cursor-help items-center rounded-full px-2 py-0.5 text-xs font-medium ring-1 ring-inset',
        isManual ? MANUAL_CLASSES : CATALOG_CLASSES,
        className,
      )}
    >
      {label}
    </span>
  )
}
