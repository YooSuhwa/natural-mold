import { act, render } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { ComposerColumn } from '../composer-column'

class ControlledResizeObserver {
  static instances: ControlledResizeObserver[] = []
  readonly observed = new Set<Element>()
  constructor(private readonly callback: ResizeObserverCallback) {
    ControlledResizeObserver.instances.push(this)
  }
  observe(target: Element) {
    this.observed.add(target)
  }
  unobserve(target: Element) {
    this.observed.delete(target)
  }
  disconnect() {
    this.observed.clear()
  }
  fire() {
    this.callback([], this as unknown as ResizeObserver)
  }
}

function setHeights(element: HTMLElement, scrollHeight: number, clientHeight: number) {
  Object.defineProperty(element, 'scrollHeight', { configurable: true, value: scrollHeight })
  Object.defineProperty(element, 'clientHeight', { configurable: true, value: clientHeight })
}

function getColumn(container: HTMLElement): HTMLElement {
  const column = container.querySelector<HTMLElement>('[data-moldy-composer-column]')
  if (!column) throw new Error('composer column not rendered')
  return column
}

function resizeAll() {
  act(() => {
    for (const observer of ControlledResizeObserver.instances) observer.fire()
  })
}

beforeEach(() => {
  ControlledResizeObserver.instances = []
  vi.stubGlobal('ResizeObserver', ControlledResizeObserver)
})

afterEach(() => vi.unstubAllGlobals())

describe('ComposerColumn (C09)', () => {
  it('scrolls only while the cards and the composer are taller than the column, so the composer stays reachable on a short screen', () => {
    const { container } = render(
      <ComposerColumn>
        <div>cards</div>
        <div>composer</div>
      </ComposerColumn>,
    )
    const column = getColumn(container)
    expect(column).not.toHaveClass('overflow-y-auto')

    setHeights(column, 478, 352)
    resizeAll()
    expect(column).toHaveClass('overflow-y-auto', 'overscroll-contain')

    setHeights(column, 300, 352)
    resizeAll()
    expect(column).not.toHaveClass('overflow-y-auto')
  })

  it('watches a card added after mount, so a second wait that makes the column overflow is noticed', () => {
    const { container, rerender } = render(
      <ComposerColumn>
        <div key="composer">composer</div>
      </ComposerColumn>,
    )
    const column = getColumn(container)
    rerender(
      <ComposerColumn>
        <div key="cards" data-testid="cards">
          cards
        </div>
        <div key="composer">composer</div>
      </ComposerColumn>,
    )
    const cards = container.querySelector('[data-testid="cards"]')
    expect(cards).not.toBeNull()
    const watched = () =>
      ControlledResizeObserver.instances.some((observer) => observer.observed.has(cards as Element))
    return Promise.resolve().then(() => {
      expect(watched()).toBe(true)
      setHeights(column, 478, 352)
      resizeAll()
      expect(column).toHaveClass('overflow-y-auto')
    })
  })
})
