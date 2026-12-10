import { act, render, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { ComponentProps } from 'react'
import type { AgUiRuntimeSection } from '../ag-ui-runtime-section'
import { ChatRuntimeSection } from '../chat-runtime-section'

const mocks = vi.hoisted(() => ({
  render: vi.fn<(props: ComponentProps<typeof AgUiRuntimeSection>) => void>(),
  listen: vi.fn(),
  resetFailure: vi.fn(),
}))

vi.mock('../ag-ui-runtime-section', () => ({
  AgUiRuntimeSection: (props: ComponentProps<typeof AgUiRuntimeSection>) => {
    mocks.render(props)
    return null
  },
}))

vi.mock('../use-browser-dictation', () => ({
  useBrowserDictation: () => ({
    adapter: { listen: mocks.listen },
    availability: 'ready',
    resetFailure: mocks.resetFailure,
  }),
}))

const options: ComponentProps<typeof ChatRuntimeSection> = {
  activeConversationId: 'conversation-1',
  activeRun: null,
  agentId: 'agent-1',
  emptyContent: null,
  latestRun: null,
  messages: [],
  onRuntimeStatusChange: vi.fn(),
  onStreamEnd: vi.fn(),
}

function latest() {
  const rendered = mocks.render.mock.lastCall?.[0]
  if (!rendered) throw new Error('AG-UI runtime was not rendered')
  return rendered
}

describe('ChatRuntimeSection', () => {
  beforeEach(() => vi.clearAllMocks())

  it('passes dictation, messages and conversation callbacks to the AG-UI runtime', async () => {
    const onHistoryDisplay = vi.fn()
    render(
      <ChatRuntimeSection {...options} chatPreset="quote" onHistoryDisplay={onHistoryDisplay} />,
    )
    await waitFor(() => expect(latest().conversationId).toBe('conversation-1'))
    expect(latest()).toMatchObject({
      agentId: 'agent-1',
      dictationAdapter: { listen: mocks.listen },
      serverMessages: [],
      onHistoryDisplay,
      onStreamEnd: options.onStreamEnd,
      threadProps: { chatPreset: 'quote', dictationAvailability: 'ready' },
    })
  })

  it('resets the composer resource context on acceptance and preserves the next draft on refresh', async () => {
    const accepted = vi.fn()
    const view = render(<ChatRuntimeSection {...options} onNewMessageAccepted={accepted} />)
    await waitFor(() =>
      expect(latest().threadProps.resourceContextResetKey).toBe('conversation-1:0'),
    )
    act(() => latest().onNewMessageAccepted?.())
    expect(latest().threadProps.resourceContextResetKey).toBe('conversation-1:1')
    expect(accepted).toHaveBeenCalledOnce()
    view.rerender(
      <ChatRuntimeSection {...options} activeRun={null} onNewMessageAccepted={accepted} />,
    )
    expect(latest().threadProps.resourceContextResetKey).toBe('conversation-1:1')
  })
})
