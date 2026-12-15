import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import {
  AssistantRuntimeProvider,
  unstable_useComposerInput,
  useExternalStoreRuntime,
  type ThreadMessageLike,
} from '@assistant-ui/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { ChatComposerTriggers } from '@/components/chat/context/chat-composer-triggers'
import type { ChatCommandDefinition } from '@/lib/chat/commands/chat-command-types'
import { useChatComposerTriggerInput } from '@/lib/chat/context/use-chat-composer-trigger-input'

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

const NO_MESSAGES: ThreadMessageLike[] = []

const searchCommand: ChatCommandDefinition = {
  id: 'search',
  label: '/search',
  description: 'Search transcript',
  acceptsArgument: true,
  availability: { kind: 'enabled' },
  execute: () => {},
}

function CommandInput() {
  const composer = unstable_useComposerInput()
  const trigger = useChatComposerTriggerInput()
  return (
    <textarea
      aria-label="Message"
      value={composer.value}
      {...trigger.ariaProps}
      onChange={(event) => {
        composer.setText(event.currentTarget.value)
        trigger.setCursorPosition(event.currentTarget.selectionStart)
      }}
      onKeyDown={(event) => trigger.handleKeyDown(event)}
    />
  )
}

function ColumnWithComposer() {
  const runtime = useExternalStoreRuntime<ThreadMessageLike>({
    messages: NO_MESSAGES,
    isRunning: false,
    onNew: async () => {},
    convertMessage: (message) => message,
  })
  return (
    <AssistantRuntimeProvider runtime={runtime}>
      <ComposerColumn>
        <div>cards</div>
        <ChatComposerTriggers
          commands={[searchCommand]}
          commandAriaLabel="Commands"
          resourceCandidates={[]}
          selectedResourceCount={0}
          resourceCategoryLabels={{
            artifact: 'Artifact',
            conversation: 'Conversation',
            file: 'File',
            skill: 'Skill',
          }}
          resourceAriaLabel="Resources"
          resourceLimitReason="Limit reached"
          onResourceSelect={() => {}}
        >
          <CommandInput />
        </ChatComposerTriggers>
      </ComposerColumn>
    </AssistantRuntimeProvider>
  )
}

describe('ComposerColumn trigger popovers (C09)', () => {
  afterEach(() => vi.restoreAllMocks())

  it('draws the slash popover outside the scrolling column, above the input, wherever the column is scrolled', async () => {
    const tops = new Map<string, number>([
      ['anchor', 400],
      ['host', 560],
    ])
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (
      this: HTMLElement,
    ) {
      const role = this.querySelector(':scope > textarea')
        ? 'anchor'
        : this.hasAttribute('data-moldy-composer-popovers')
          ? 'host'
          : null
      const top = role ? (tops.get(role) ?? 0) : 0
      return {
        top,
        left: role === 'anchor' ? 32 : 16,
        width: role === 'anchor' ? 288 : 320,
        height: 0,
      } as DOMRect
    })
    const { container } = render(<ColumnWithComposer />)
    const column = getColumn(container)
    setHeights(column, 478, 352)
    resizeAll()
    expect(column).toHaveClass('overflow-y-auto')

    const input = screen.getByRole('textbox', { name: 'Message' })
    fireEvent.change(input, { target: { value: '/sea', selectionStart: 4, selectionEnd: 4 } })
    const popover = await screen.findByRole('listbox', { name: 'Commands' })

    expect(column.contains(popover)).toBe(false)
    const layer = popover.parentElement as HTMLElement
    await waitFor(() => expect(layer.style.top).toBe('-160px'))
    expect(layer.style.left).toBe('16px')
    expect(layer.style.width).toBe('288px')

    tops.set('anchor', 274)
    await waitFor(() => expect(layer.style.top).toBe('-286px'))
  })
})
