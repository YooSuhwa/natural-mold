import { expect, expectTypeOf, it, vi } from 'vitest'
import { useEffect } from 'react'
import { render, screen, waitFor } from '../../../../tests/test-utils'
import { mockAgent, mockConversation } from '../../../../tests/mocks/fixtures'
import { MoldyChat, type MoldyChatProps } from '../moldy-chat'
import type { ChatRuntimeSectionProps } from '../chat-runtime-section'
import { moldyAttachmentAdapter } from '@/lib/chat/attachment-adapter'

const mountRuntime = vi.hoisted(() => vi.fn())
const lastRuntime = vi.hoisted(() => vi.fn<(props: ChatRuntimeSectionProps) => void>())
vi.mock('../chat-runtime-section', () => ({
  ChatRuntimeSection: function Runtime(props: ChatRuntimeSectionProps) {
    const { activeConversationId, onHistoryDisplay } = props
    lastRuntime(props)
    useEffect(() => {
      mountRuntime(activeConversationId)
    }, [activeConversationId])
    useEffect(() => {
      onHistoryDisplay?.(activeConversationId, { messages: [], conversation_source: 'ui' })
    }, [activeConversationId, onHistoryDisplay])
    return <div>{activeConversationId}</div>
  },
}))

it('resolves a chat from its conversation ID and applies feature overrides on the same conversation', async () => {
  const conversationId = mockConversation.id
  const page = render(
    <MoldyChat
      preset="conversation"
      conversationId={conversationId}
      features={{ attachments: true, steer: false, queue: false }}
    />,
  )
  await screen.findByText(conversationId)
  await waitFor(() =>
    expect(lastRuntime.mock.lastCall?.[0]).toMatchObject({
      agentId: mockConversation.agent_id,
      enableRunSteer: false,
      enableMessageQueue: false,
      attachmentAdapter: moldyAttachmentAdapter,
      readOnlyConversation: false,
    }),
  )
  page.rerender(
    <MoldyChat
      preset="conversation"
      conversationId={conversationId}
      features={{ attachments: false, steer: true, queue: true }}
    />,
  )
  await waitFor(() =>
    expect(lastRuntime.mock.lastCall?.[0]).toMatchObject({
      activeConversationId: conversationId,
      enableRunSteer: true,
      enableMessageQueue: true,
      attachmentAdapter: undefined,
    }),
  )
})

it('keeps the history reader mounted when the page finishes fetching agent metadata', async () => {
  mountRuntime.mockClear()
  const conversationId = mockConversation.id
  const page = render(
    <MoldyChat preset="conversation" conversationId={conversationId} agentId={mockAgent.id} />,
  )
  await screen.findByText(conversationId)
  const mounts = mountRuntime.mock.calls.length
  expect(mounts).toBeGreaterThan(0)
  page.rerender(
    <MoldyChat
      preset="conversation"
      conversationId={conversationId}
      agentId={mockAgent.id}
      agent={mockAgent}
    />,
  )
  await waitFor(() => expect(lastRuntime.mock.lastCall?.[0].agentName).toBe(mockAgent.name))
  expect(mountRuntime).toHaveBeenCalledTimes(mounts)
})

it('accepts the documented preset inputs and rejects unsupported combinations at compile time', () => {
  expectTypeOf<{ preset: 'conversation'; agentId: string }>().toMatchTypeOf<MoldyChatProps>()
  expectTypeOf<{ preset: 'agentBuilder'; sessionId: string }>().toMatchTypeOf<MoldyChatProps>()
  type Quote = Extract<MoldyChatProps, { preset: 'quote' }>
  expectTypeOf<keyof NonNullable<Quote['features']>>().toEqualTypeOf<'steer' | 'queue'>()
  expectTypeOf<keyof Extract<MoldyChatProps, { preset: 'shared' }>>().toEqualTypeOf<
    'preset' | 'transcript'
  >()
})
