import {
  conflictingSlots,
  selectableOptions,
  tints,
  type Appearance,
  type ItemSlot,
} from '@moldy/moldy-character/appearance'
import { itemsFor } from '@moldy/moldy-character/catalog'

export const DRESS_UP_PARTS = ['shape', 'top', 'head', 'face', 'neck', 'hand'] as const
export type DressUpPart = (typeof DRESS_UP_PARTS)[number]

export interface WornItem {
  slot: ItemSlot
  id: string
}

const READING_ORDER: readonly ItemSlot[] = ['head', 'face', 'neck', 'hand', 'top']

export function wornItems(look: Appearance): WornItem[] {
  return READING_ORDER.filter((slot) => look[slot] !== 'none').map((slot) => ({
    slot,
    id: look[slot],
  }))
}

export function wear(look: Appearance, slot: ItemSlot, id: string) {
  const removed = conflictingSlots(look, slot, id).map((other) => ({
    slot: other,
    id: look[other],
  }))
  const bare = Object.fromEntries(removed.map((item) => [item.slot, 'none']))
  return { look: { ...look, ...bare, [slot]: id } as Appearance, removed }
}

const GROUPED_FROM = 30
const GROUPS = ['office', 'work', 'general'] as const
export type ItemGroupId = (typeof GROUPS)[number]

export interface ItemGroup {
  id: ItemGroupId | null
  items: string[]
}

export function itemGroups(slot: ItemSlot, keep: readonly string[] = []): ItemGroup[] {
  const items = itemsFor(slot, { includeHidden: true }).filter(
    (item) => !item.hidden || keep.includes(item.id),
  )
  if (items.length <= GROUPED_FROM) return [{ id: null, items: items.map((item) => item.id) }]
  return GROUPS.map((id) => ({
    id,
    items: items.filter((item) => item.category === id).map((item) => item.id),
  })).filter((group) => group.items.length > 0)
}

const SHAPE_ODDS = ['normal', 'normal', 'normal', 'tall', 'chubby', 'chubby', 'mini'] as const
const WORN_BELOW: readonly ItemSlot[] = ['head', 'face', 'neck', 'hand']
const TOP_ODDS = 0.8
const PAIR_ODDS = 0.6

export function randomOutfit(before: Appearance, random: () => number = Math.random): Appearance {
  const pick = <T>(values: readonly T[]) => values[Math.floor(random() * values.length)]
  let look: Appearance = {
    tint: pick(tints.filter((tint) => tint !== before.tint.toLowerCase())),
    shape: pick(SHAPE_ODDS),
    top: 'none',
    head: 'none',
    face: 'none',
    neck: 'none',
    hand: 'none',
  }
  const left = [...WORN_BELOW]
  const slots: ItemSlot[] = random() < TOP_ODDS ? ['top'] : []
  for (let count = random() < PAIR_ODDS ? 2 : 3; count > 0; count--)
    slots.push(...left.splice(Math.floor(random() * left.length), 1))
  for (const slot of slots) {
    const choices = selectableOptions(slot, undefined, look).filter((id) => id !== 'none')
    if (choices.length) look = { ...look, [slot]: pick(choices) }
  }
  return look
}
