import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, renderHook } from '@testing-library/react'
import type { PropsWithChildren } from 'react'
import { expect, it } from 'vitest'
import { conversationKeys } from '../use-conversations'
import { useConversationTitle, withholdConversationTitle } from '../use-conversation-title'

it('hides a withheld conversation across title caches, including late navigator responses', () => {
  const client = new QueryClient()
  const id = 'held-chat'
  const agent = 'agent'
  const other = { id: 'other-chat', title: 'Other title' }
  const keys = [
    conversationKeys.detail(id),
    conversationKeys.list(agent),
    conversationKeys.pages(agent, { limit: 30 }),
    conversationKeys.globalPages({ limit: 8 }),
  ]
  function publish(title: string) {
    const row = { id, title }
    const page = { pages: [{ items: [other, row], next_cursor: null }], pageParams: [undefined] }
    client.setQueryData(keys[0], row)
    client.setQueryData(keys[1], [row, other])
    for (const key of keys.slice(2)) client.setQueryData(key, page)
  }
  publish('synthetic-old-title@example.test')
  const view = renderHook(
    () => useConversationTitle(agent, id, 'Fallback', { detailEnabled: false }),
    {
      wrapper: ({ children }: PropsWithChildren) => (
        <QueryClientProvider client={client}>{children}</QueryClientProvider>
      ),
    },
  )
  expect(view.result.current).toBe('synthetic-old-title@example.test')
  let release!: () => void
  act(() => {
    release = withholdConversationTitle(client, agent, id)
  })
  expect(view.result.current).toBe('Fallback')
  act(() => publish('synthetic-late-title@example.test'))
  expect(view.result.current).toBe('Fallback')
  for (const key of keys) {
    expect(JSON.stringify(client.getQueryData(key))).not.toContain('@example.test')
  }
  expect(client.getQueryData(keys[1])).toEqual([{ id, title: null }, other])
  act(() => {
    release()
    publish('Safe title')
  })
  expect(view.result.current).toBe('Safe title')
  view.unmount()
  client.clear()
})
