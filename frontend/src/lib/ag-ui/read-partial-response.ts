import { z } from 'zod'
import { apiFetch } from '@/lib/api/client'

const framePage = z.object({
  frames: z.array(z.object({ event: z.record(z.string(), z.unknown()) })),
  cursor: z.string().nullable(),
  hasMore: z.boolean(),
})

export async function readAgUiPartialResponse(
  conversationId: string,
  runId: string,
  signal: AbortSignal,
) {
  const path = `/api/conversations/${encodeURIComponent(conversationId)}/ag-ui/events`
  const query = new URLSearchParams({ physicalRunId: runId })
  const cursors = new Set<string>()
  const rootReplies = new Set<string>()
  const text: string[] = []
  for (;;) {
    const page = framePage.parse(await apiFetch<unknown>(`${path}?${query}`, { signal }))
    for (const { event } of page.frames) {
      if (event.subagentRunId || typeof event.messageId !== 'string') continue
      if (event.type === 'TEXT_MESSAGE_START' && event.role === 'assistant') {
        rootReplies.add(event.messageId)
      }
      if (
        event.type === 'TEXT_MESSAGE_CONTENT' &&
        rootReplies.has(event.messageId) &&
        typeof event.delta === 'string'
      ) {
        text.push(event.delta)
      }
    }
    if (!page.hasMore) return text.join('')
    if (!page.cursor || cursors.has(page.cursor)) throw new Error('Replay cursor did not advance.')
    cursors.add(page.cursor)
    query.set('after', page.cursor)
  }
}
