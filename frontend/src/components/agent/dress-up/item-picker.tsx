'use client'
import dressUp from './dress-up.module.css'

import { useLayoutEffect, useMemo, useRef, useState } from 'react'
import { useTranslations } from 'next-intl'
import type { Appearance, ItemSlot } from '@moldy/moldy-character/appearance'
import { itemGroups } from '@/lib/agents/dress-up/outfit'
import { useDressUpNames } from '@/lib/agents/dress-up/use-names'
import { Choice, Choices } from './choices'

const EDGE_PX = 24

interface ItemPickerProps {
  slot: ItemSlot
  look: Appearance
  tint: string
  onPick: (id: string) => void
}

export function ItemPicker({ slot, look, tint, onPick }: ItemPickerProps) {
  const t = useTranslations('agent.dressUp')
  const names = useDressUpNames()
  const worn = look[slot]
  const [first] = useState(worn)
  const groups = useMemo(() => itemGroups(slot, [first, worn]), [slot, first, worn])
  const host = useRef<HTMLDivElement>(null)

  useLayoutEffect(() => {
    const scroller = host.current?.closest<HTMLElement>('[data-dress-up-scroll]')
    const chosen = host.current?.querySelector<HTMLElement>('[aria-checked=true]')
    if (!scroller || !chosen) return
    const box = chosen.getBoundingClientRect()
    const frame = scroller.getBoundingClientRect()
    if (box.bottom <= frame.bottom - EDGE_PX) return
    scroller.scrollTop += box.top - frame.top - (frame.height - box.height) / 2
  }, [slot])

  const cell = (id: string) => (
    <Choice
      key={id}
      part={slot}
      id={id}
      tint={tint}
      label={names.item(slot, id)}
      selected={worn === id}
      onPick={() => onPick(id)}
    />
  )

  return (
    <div ref={host}>
      <Choices label={t('itemsOf', { part: names.part(slot) })} className={dressUp.groups}>
        {groups.map((group, index) => (
          <div key={group.id ?? 'all'}>
            {group.id ? <p className={dressUp.heading}>{t(`groups.${group.id}`)}</p> : null}
            <div className={dressUp.choices}>
              {index === 0 ? cell('none') : null}
              {group.items.map(cell)}
            </div>
          </div>
        ))}
      </Choices>
    </div>
  )
}
