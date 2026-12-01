import { MessageSchema } from '@ag-ui/core/schemas'
import type { APIRequestContext } from '@playwright/test'
import { API_BASE, apiGetJson, isRecord } from '../fixtures'

export async function readAgUiSnapshot(
  request: APIRequestContext,
  conversationId: string,
) {
  const raw: unknown = await apiGetJson(
    request,
    `${API_BASE}/api/conversations/${encodeURIComponent(conversationId)}/ag-ui/snapshot`,
  )
  if (
    !isRecord(raw) ||
    raw.threadId !== conversationId ||
    !Array.isArray(raw.messages) ||
    !Array.isArray(raw.messageLinks)
  ) {
    throw new Error('Invalid AG-UI snapshot for the conversation')
  }
  return {
    raw,
    messages: raw.messages.map((message: unknown) => MessageSchema.parse(message)),
    links: raw.messageLinks.filter(isRecord),
  }
}

export function snapshotToolCalls(messages: Awaited<ReturnType<typeof readAgUiSnapshot>>['messages']) {
  return messages.flatMap((message) => (message.role === 'assistant' ? message.toolCalls ?? [] : []))
}

export async function readOwnedChatMessages(request: APIRequestContext, conversationId: string) {
  const raw: unknown = await apiGetJson(
    request,
    `${API_BASE}/api/conversations/${encodeURIComponent(conversationId)}/messages`,
  )
  if (!isRecord(raw) || !Array.isArray(raw.messages) || !raw.messages.every(isRecord)) {
    throw new Error('Invalid retained chat message envelope')
  }
  return raw.messages as Record<string, unknown>[]
}

/** Runtime fixtures compare provider tool IDs from the owned checkpoint transcript. */
export function resultsForStoredToolCall(messages: Record<string, unknown>[], toolCallId: string) {
  return messages.flatMap((message) =>
    message.role === 'tool' &&
    message.tool_call_id === toolCallId &&
    typeof message.content === 'string'
      ? [message.content]
      : [],
  )
}
