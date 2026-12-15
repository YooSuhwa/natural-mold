import { render } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { ConnectionCardsArea } from '../connection-cards-area'

function withContentHeight(height: number) {
  return vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue({
    height,
  } as DOMRect)
}

afterEach(() => vi.restoreAllMocks())

describe('ConnectionCardsArea (C09)', () => {
  it('keeps one card’s worth of room for cards taller than that, so a short screen cannot squeeze them to nothing', () => {
    withContentHeight(430)
    const { container } = render(
      <ConnectionCardsArea>
        <p>card</p>
      </ConnectionCardsArea>,
    )
    const area = container.querySelector('[data-moldy-connection-cards]')
    expect(area).toHaveClass('min-h-28', 'max-h-72', 'overflow-y-auto')
    expect(area).not.toHaveClass('min-h-0')
  })

  it('keeps a short notice whole instead of reserving empty room', () => {
    withContentHeight(64)
    const { container } = render(
      <ConnectionCardsArea>
        <p>notice</p>
      </ConnectionCardsArea>,
    )
    const area = container.querySelector('[data-moldy-connection-cards]')
    expect(area).toHaveClass('shrink-0')
    expect(area).not.toHaveClass('min-h-28')
  })
})
