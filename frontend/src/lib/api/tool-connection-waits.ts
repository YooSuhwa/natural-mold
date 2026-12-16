import { apiFetch } from './client'
import { parseConnectionWaitResponse, type ConnectionWaitUpdate } from '@/lib/chat/connection-wait'

function waitPath(conversationId: string, waitId: string): string {
  return `/api/conversations/${encodeURIComponent(conversationId)}/tool-connection-waits/${encodeURIComponent(waitId)}`
}

export const toolConnectionWaitsApi = {
  async get(conversationId: string, waitId: string): Promise<ConnectionWaitUpdate> {
    return parseConnectionWaitResponse(
      await apiFetch<unknown>(waitPath(conversationId, waitId), { cache: 'no-store' }),
    )
  },
  async check(conversationId: string, waitId: string): Promise<ConnectionWaitUpdate> {
    return parseConnectionWaitResponse(
      await apiFetch<unknown>(waitPath(conversationId, waitId) + '/check', { method: 'POST' }),
    )
  },
  async cancel(conversationId: string, waitId: string): Promise<ConnectionWaitUpdate> {
    return parseConnectionWaitResponse(
      await apiFetch<unknown>(waitPath(conversationId, waitId) + '/cancel', { method: 'POST' }),
    )
  },
}

export type ToolConnectionWaitsApi = typeof toolConnectionWaitsApi
