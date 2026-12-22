'use client'
import dressUp from './dress-up.module.css'

import { useTranslations } from 'next-intl'
import type { Appearance, ItemSlot } from '@moldy/moldy-character/appearance'
import { wornItems } from '@/lib/agents/dress-up/outfit'
import { useDressUpNames } from '@/lib/agents/dress-up/use-names'
import { PartPicture } from './picture'
import { useTintShades } from './use-tint-shades'
import { shadeVariables } from './css-variables'

interface WornItemsProps {
  look: Appearance
  small?: boolean
  disabled?: boolean
  wanted?: boolean
  onPick?: (slot: ItemSlot) => void
}

export function WornItems({ look, small, disabled, wanted, onPick }: WornItemsProps) {
  const t = useTranslations('agent.dressUp')
  const names = useDressUpNames()
  const shades = useTintShades(look.tint)
  const items = wornItems(look)
  if (!items.length) return null
  return (
    <ul
      ref={shadeVariables(shades)}
      className={dressUp.worn}
      data-small={small || undefined}
      aria-label={t('worn')}
    >
      {items.map(({ slot, id }) => {
        const name = names.item(slot, id)
        const face = (
          <>
            <PartPicture part={slot} id={id} tint={look.tint} itemOnly wanted={wanted} />
            {name}
          </>
        )
        return (
          <li key={slot}>
            {onPick ? (
              <button
                type="button"
                className={dressUp.wornItem}
                disabled={disabled}
                aria-label={t('changeItem', { item: name })}
                onClick={() => onPick(slot)}
              >
                {face}
              </button>
            ) : (
              <span className={dressUp.wornItem}>{face}</span>
            )}
          </li>
        )
      })}
    </ul>
  )
}
