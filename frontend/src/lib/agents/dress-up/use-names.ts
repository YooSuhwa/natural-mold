import { useCallback, useMemo } from 'react'
import { useLocale, useTranslations } from 'next-intl'
import { tints, type Appearance, type ItemSlot } from '@moldy/moldy-character/appearance'
import { itemsFor } from '@moldy/moldy-character/catalog'
import type { DressUpPart } from './outfit'

export function useDressUpNames() {
  const t = useTranslations('agent.dressUp')
  const english = useLocale().startsWith('en')
  const item = useCallback(
    (slot: ItemSlot, id: string) => {
      const found = itemsFor(slot, { includeHidden: true }).find((entry) => entry.id === id)
      if (!found) return t('none')
      return english ? found.en : found.ko
    },
    [english, t],
  )
  return useMemo(
    () => ({
      item,
      part: (part: DressUpPart) => t(`parts.${part}`),
      shape: (shape: Appearance['shape']) => t(`shapes.${shape}`),
      tint: (tint: string) => {
        const preset = tints.find((color) => color === tint.toLowerCase())
        return preset ? t(`tints.${preset.slice(1)}`) : tint.toUpperCase()
      },
      worn: (part: DressUpPart, look: Appearance) =>
        part === 'shape' ? t(`shapes.${look.shape}`) : item(part, look[part]),
    }),
    [item, t],
  )
}
