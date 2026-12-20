import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { renderHook, waitFor } from '@testing-library/react'
import type { ReactNode } from 'react'
import { afterEach, expect, it, vi } from 'vitest'

import { ApiError } from '@/lib/api/errors'
import { conversationQueryKeys } from '@/lib/query-keys/conversations'
import * as assistant from '@/lib/api/assistant'
import * as childrenApi from '@/lib/api/child-tasks'
import { conversationInboxApi } from '@/lib/api/conversation-inbox'
import { conversationRunSteersApi } from '@/lib/api/conversation-run-steers'
import { useChildTasks } from '../use-child-tasks'
import { useAgentInboxSteers } from '../use-conversation-inbox'
import { useRunSteerHistory } from '../use-conversation-run-steers'
import { useAssistantChatBinding } from '../use-private-chat'

vi.mock('@assistant-ui/react', () => ({ useAuiState: () => false }))
vi.mock('../use-feature-settings', () => ({
  CHAT_STEER: 'chat.steer',
  useAgentInboxAccepting: () => true,
  useFeatureEnabled: () => true,
}))

afterEach(() => vi.restoreAllMocks())

function mountChat<T>(hook: () => T) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return renderHook(hook, {
    reactStrictMode: true,
    wrapper: ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    ),
  })
}

it('binds the settings assistant once on Strict Mode mount and cancels on real unmount', async () => {
  const bind = vi
    .spyOn(assistant, 'bindAssistantConversation')
    .mockImplementation(() => new Promise<assistant.AssistantConversation>(() => {}))
  const { unmount } = mountChat(() =>
    useAssistantChatBinding('org', 'user', 'agent', 'settings', true),
  )
  await waitFor(() => expect(bind).toHaveBeenCalled())
  expect(bind).toHaveBeenCalledTimes(1)
  const signal = bind.mock.calls[0][2]
  expect(signal?.aborted).toBe(false)
  unmount()
  expect(signal?.aborted).toBe(true)
})

it('sends each conversation read once across Strict Mode subscription replay', async () => {
  const tasks = vi.spyOn(childrenApi, 'listChildTasks').mockResolvedValue({
    enabled: true,
    allow_legacy_details: false,
    items: [],
    next_offset: null,
  })
  const inbox = vi.spyOn(conversationInboxApi, 'list').mockResolvedValue([])
  const steers = vi.spyOn(conversationRunSteersApi, 'list').mockResolvedValue([])
  mountChat(() => {
    useChildTasks('conversation')
    useAgentInboxSteers('conversation', true)
    useRunSteerHistory('conversation')
  })
  await waitFor(() => {
    for (const read of [tasks, inbox, steers]) expect(read).toHaveBeenCalled()
  })
  expect([tasks, inbox, steers].map((read) => read.mock.calls.length)).toEqual([1, 1, 1])
})

it.each([
  new ApiError(404, 'NOT_FOUND', 'hidden'),
  new ApiError(409, 'no_organization', 'hidden'),
  new ApiError(503, 'CONVERSATION_GATE_STALE_POLICY', 'hidden'),
])('clears private pages on a refused history refresh (%s)', async (error) => {
  const client = new QueryClient()
  const keys = [
    conversationQueryKeys.steers('c'),
    conversationQueryKeys.steersBefore('c', 100),
    conversationQueryKeys.inbox('c'),
  ]
  const other = conversationQueryKeys.steers('other')
  for (const key of [...keys, other]) client.setQueryData(key, [{ id: 'old', text: 'previous' }])
  vi.spyOn(conversationRunSteersApi, 'list').mockRejectedValueOnce(error).mockResolvedValue([])
  const { result, unmount } = renderHook(() => useRunSteerHistory('c'), {
    wrapper: ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    ),
  })
  await waitFor(() => expect(result.current.history.isError).toBe(true))
  for (const key of keys) expect(client.getQueryData(key)).toEqual([])
  expect(client.getQueryData(other)).toHaveLength(1)
  await result.current.history.refetch()
  await waitFor(() => expect(result.current.history.isSuccess).toBe(true))
  unmount()
  client.clear()
})
