import { act, renderHook } from '@testing-library/react'
import { QueryClientProvider, type QueryClient } from '@tanstack/react-query'
import { NextIntlClientProvider } from 'next-intl'
import type { ReactNode } from 'react'
import { afterEach, expect, it, vi } from 'vitest'

import { useConversationRowActions } from '@/components/chat/use-conversation-row-actions'
import { conversationsApi } from '@/lib/api/conversations'
import { conversationKeys, useMarkConversationRead } from '@/lib/hooks/use-conversations'
import type { Conversation } from '@/lib/types'
import messages from '../../../../messages/ko.json'
import { createTestQueryClient } from '../../../../tests/test-utils'

vi.mock('next/navigation', () => ({ useRouter: () => ({ push: vi.fn() }) }))

const LIST = conversationKeys.list('agent-1')

function row(id: string, last_activity_at: string): Conversation {
  return {
    id,
    agent_id: 'agent-1',
    title: id,
    is_pinned: false,
    unread_count: 1,
    last_read_at: null,
    last_unread_at: last_activity_at,
    last_activity_source: 'user',
    last_activity_at,
    created_at: '2026-12-01T00:00:00Z',
    updated_at: last_activity_at,
    active_run: null,
  }
}

const NEW = row('new', '2026-12-29T03:00:00Z')
const OLD = row('old', '2026-12-28T03:00:00Z')

function setup() {
  const client = createTestQueryClient()
  client.setQueryData(LIST, [NEW, OLD])
  const wrapper = ({ children }: { children: ReactNode }) => (
    <NextIntlClientProvider locale="ko" messages={messages}>
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    </NextIntlClientProvider>
  )
  return { client, wrapper }
}

function order(client: QueryClient) {
  return client
    .getQueryData<Conversation[]>(LIST)
    ?.map(({ id, last_activity_at }) => [id, last_activity_at])
}

const UNCHANGED = [
  ['new', NEW.last_activity_at],
  ['old', OLD.last_activity_at],
]

afterEach(() => {
  vi.restoreAllMocks()
})

it('keeps the list in place when an older conversation is read', async () => {
  const { client, wrapper } = setup()
  vi.spyOn(conversationsApi, 'markRead').mockResolvedValue({
    ...OLD,
    unread_count: 0,
    updated_at: '2026-12-29T09:00:00Z',
  })
  const { result } = renderHook(() => useMarkConversationRead('agent-1'), { wrapper })

  await act(() => result.current.mutateAsync('old'))

  expect(order(client)).toEqual(UNCHANGED)
  expect(client.getQueryData<Conversation[]>(LIST)?.[1].unread_count).toBe(0)
})

it('keeps the list in place while an older conversation is pinned', async () => {
  const { client, wrapper } = setup()
  let finish!: (value: Conversation) => void
  vi.spyOn(conversationsApi, 'update').mockReturnValue(
    new Promise((resolve) => {
      finish = resolve
    }),
  )
  const { result } = renderHook(() => useConversationRowActions({}), { wrapper })

  await act(async () => result.current.togglePin(OLD))
  expect(client.getQueryData<Conversation[]>(LIST)?.[1].is_pinned).toBe(true)
  expect(order(client)).toEqual(UNCHANGED)

  await act(async () => finish({ ...OLD, is_pinned: true, updated_at: '2026-12-29T09:00:00Z' }))
  expect(order(client)).toEqual(UNCHANGED)
})
