import type { Appearance } from '@moldy/moldy-character/appearance'
import { ItemPicker } from '@/components/agent/dress-up/item-picker'
import { render, screen } from '../../test-utils'

vi.mock('@moldy/moldy-character/catalog', async (importOriginal) => {
  const real = await importOriginal<typeof import('@moldy/moldy-character/catalog')>()
  const itemsFor: typeof real.itemsFor = (slot, options) =>
    real
      .itemsFor(slot, { includeHidden: true })
      .map((item) => (item.slot + '/' + item.id === 'head/crown' ? { ...item, hidden: true } : item))
      .filter((item) => options?.includeHidden || !item.hidden)
  return { ...real, itemsFor }
})

const BARE: Appearance = {
  tint: '#7cbcf0',
  shape: 'normal',
  top: 'none',
  head: 'none',
  face: 'none',
  neck: 'none',
  hand: 'none',
}

function picker(head: Appearance['head']) {
  return <ItemPicker slot="head" look={{ ...BARE, head }} tint={BARE.tint} onPick={() => {}} />
}

const crown = () => screen.queryByRole('radio', { name: '왕관' })

describe('an item no longer offered', () => {
  it('can be reached again when undo puts it back on', () => {
    const { rerender } = render(picker('none'))
    expect(crown()).not.toBeInTheDocument()
    rerender(picker('crown'))
    expect(crown()).toBeChecked()
    expect(crown()).toHaveAttribute('tabindex', '0')
    rerender(picker('beret'))
    expect(crown()).not.toBeInTheDocument()
  })

  it('stays on the list while the tab it was worn on is open', () => {
    const { rerender } = render(picker('crown'))
    rerender(picker('beret'))
    expect(crown()).toBeInTheDocument()
    expect(crown()).not.toBeChecked()
  })
})
