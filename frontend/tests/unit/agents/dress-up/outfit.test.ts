import {
  conflictingSlots,
  itemSlots,
  parseAppearanceRecord,
  type Appearance,
} from '@moldy/moldy-character/appearance'
import { itemsFor } from '@moldy/moldy-character/catalog'
import { itemGroups, randomOutfit, wear, wornItems } from '@/lib/agents/dress-up/outfit'

const AGENT = '0b6f1d2e-4c1a-4a52-9f0e-3d2c1b0a9f8e'
const BARE: Appearance = {
  tint: '#7cbcf0',
  shape: 'normal',
  top: 'none',
  head: 'none',
  face: 'none',
  neck: 'none',
  hand: 'none',
}

function seeded(seed: number) {
  let state = seed
  return () => {
    state = (state * 16807) % 2147483647
    return (state - 1) / 2147483646
  }
}

describe('wear', () => {
  it('takes off only the items that cannot be worn together and names them', () => {
    const before: Appearance = { ...BARE, face: 'cateye', neck: 'scarf', top: 'sprout' }
    const { look, removed } = wear(before, 'head', 'beanie')
    expect(look).toEqual({ ...before, head: 'beanie', face: 'none' })
    expect(removed).toEqual([{ slot: 'face', id: 'cateye' }])
    expect(before.face).toBe('cateye')
  })

  it('works in the other direction as well', () => {
    const { look, removed } = wear({ ...BARE, head: 'headphones' }, 'face', 'stage-mic')
    expect(look).toEqual({ ...BARE, face: 'stage-mic' })
    expect(removed).toEqual([{ slot: 'head', id: 'headphones' }])
  })

  it('takes nothing off when the items go together or the slot is emptied', () => {
    const before: Appearance = { ...BARE, head: 'beret', face: 'glasses' }
    expect(wear(before, 'neck', 'bowtie').removed).toEqual([])
    expect(wear(before, 'head', 'none')).toEqual({
      look: { ...before, head: 'none' },
      removed: [],
    })
  })
})

describe('wornItems', () => {
  it('lists worn items from the hat down and leaves empty slots out', () => {
    const look: Appearance = { ...BARE, top: 'sprout', head: 'beret', hand: 'mug' }
    expect(wornItems(look)).toEqual([
      { slot: 'head', id: 'beret' },
      { slot: 'hand', id: 'mug' },
      { slot: 'top', id: 'sprout' },
    ])
    expect(wornItems(BARE)).toEqual([])
  })
})

describe('itemGroups', () => {
  it('keeps a short list whole and splits a long one without losing or repeating items', () => {
    for (const slot of itemSlots) {
      const all = itemsFor(slot).map((item) => item.id)
      const groups = itemGroups(slot)
      expect(groups.flatMap((group) => group.items).toSorted()).toEqual(all.toSorted())
      expect(groups.every((group) => group.items.length > 0)).toBe(true)
      if (all.length <= 30) expect(groups.map((group) => group.id)).toEqual([null])
      else expect(groups.map((group) => group.id)).not.toContain(null)
    }
    expect(itemGroups('hand').length).toBeGreaterThan(1)
  })
})

describe('randomOutfit', () => {
  it('always changes the color and gives a savable look without clashing items', () => {
    const random = seeded(20261222)
    let look = BARE
    for (let turn = 0; turn < 400; turn++) {
      const next = randomOutfit(look, random)
      expect(next.tint).not.toBe(look.tint)
      expect(itemSlots.flatMap((slot) => conflictingSlots(next, slot, next[slot]))).toEqual([])
      expect(
        parseAppearanceRecord(
          { agent_id: AGENT, version: 1, can_edit: true, appearance: next },
          AGENT,
        ).appearance,
      ).toEqual(next)
      expect(wornItems(next).length).toBeGreaterThanOrEqual(2)
      expect(wornItems(next).length).toBeLessThanOrEqual(4)
      look = next
    }
  })
})
