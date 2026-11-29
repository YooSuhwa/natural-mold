import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { renderHook, waitFor } from '@testing-library/react'
import type { ReactNode } from 'react'
import { beforeEach, expect, it, vi } from 'vitest'
import { conversationInboxApi } from '@/lib/api/conversation-inbox'
import { conversationRunSteersApi, RUN_STEER_PAGE_SIZE } from '@/lib/api/conversation-run-steers'
import { featureSettingsApi } from '@/lib/api/feature-settings'
import { conversationQueryKeys } from '@/lib/query-keys/conversations'
import { useAgentInboxSteers } from '../use-conversation-inbox'

beforeEach(() => {
  vi.restoreAllMocks()
  vi.spyOn(conversationInboxApi, 'list').mockResolvedValue([])
  vi.spyOn(conversationRunSteersApi, 'list').mockResolvedValue([])
})

it.each([
  { accepting: false, rows: [], reads: 0 },
  { accepting: true, rows: [], reads: 1 },
  { accepting: false, rows: [{ source: 'conversation_message', status: 'applied' }], reads: 0 },
  { accepting: false, rows: [{ source: 'user_steer', status: 'held' }], reads: 0 },
  { accepting: false, rows: [{ source: 'subagent_result', status: 'held' }], reads: 1 },
  { accepting: false, rows: Array(RUN_STEER_PAGE_SIZE).fill({ source: 'user_steer' }), reads: 1 },
  { accepting: undefined, rows: [], reads: 0 },
  { accepting: undefined, reason: 'operator_stop', rows: [], reads: 0 },
  { accepting: undefined, reason: 'company_off', rows: [], reads: 1 },
])(
  'observes the inbox when accepting=$accepting or the history may contain outstanding agent input',
  async ({ accepting, reason, rows, reads }) => {
    const client = new QueryClient()
    vi.spyOn(featureSettingsApi, 'mine').mockResolvedValue({
      settings: reason
        ? [
            {
              key: 'chat.conversation_messages',
              reason,
              source: 'default',
              blocked_by: null,
              value: false,
              choices: [false, true],
              editable: false,
            },
          ]
        : [],
      inbox_agent_sources_enabled: accepting,
    })
    client.setQueryData(conversationQueryKeys.steers('c'), rows)
    const { unmount } = renderHook(() => useAgentInboxSteers('c', true), {
      wrapper: ({ children }: { children: ReactNode }) => (
        <QueryClientProvider client={client}>{children}</QueryClientProvider>
      ),
    })
    await waitFor(() => {
      expect(client.isFetching()).toBe(0)
      expect(conversationInboxApi.list).toHaveBeenCalledTimes(reads)
    })
    expect(conversationRunSteersApi.list).not.toHaveBeenCalled()
    unmount()
    client.clear()
  },
)
